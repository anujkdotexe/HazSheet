"""FastAPI router for upload batches, PDF/Excel uploads, deletion, and pre-check."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Any

import anyio
from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile, status
from fastapi.responses import JSONResponse

from sds_core.runtime.store.app_accounts import ACTION_DELETION

from .precheck import run_batch_precheck
from .samples import sample_for_batch
from .security import current_user_id
from .settings import AppSettings
from .store import AppStore, BatchLimitExceededError
from .uploads import (
    UploadValidationError,
    _validate_and_read_excel_sync,
    batch_dir,
    batch_file_path,
    batch_files_dir,
    batch_list_path,
    delete_batch_dir,
    promote_temp_file,
    remove_file_quietly,
    sanitise_display_filename,
    stream_excel_list_to_temp,
    stream_pdf_to_temp,
)
from .uploads_zip import stream_and_extract_zip

router = APIRouter(prefix="/api/batches", tags=["batches"])


def _deps(request: Request) -> tuple[AppSettings, AppStore]:
    return request.app.state.settings, request.app.state.store


def _require_batch(store: AppStore, batch_id: str, user_id: str) -> dict[str, Any]:
    batch = store.get_batch(batch_id, user_id)
    if batch is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Batch not found")
    return batch


def _commit_staged_files_sync(
    store: AppStore,
    settings: AppSettings,
    batch_id: str,
    user_id: str,
    staged: list[tuple[str, Path, Path, str, int, str]],
) -> list[dict[str, Any]]:
    if not staged:
        return []
    moved_paths: list[Path] = []
    records: list[dict[str, Any]] = []
    try:
        for file_id, temp_path, final_path, display_name, size_bytes, sha256 in staged:
            promote_temp_file(temp_path, final_path)
            moved_paths.append(final_path)
            records.append(
                {
                    "file_id": file_id,
                    "name": display_name,
                    "size_bytes": size_bytes,
                    "sha256": sha256,
                }
            )
        saved = store.add_batch_files(
            batch_id,
            user_id,
            records,
            max_files=settings.max_files_per_batch,
            max_bytes=settings.max_batch_bytes,
        )
        kept = {str(rec["file_id"]) for rec in saved}
        for file_id, _, final_path, _, _, _ in staged:
            if file_id not in kept:  # duplicate upload: drop the second copy
                remove_file_quietly(final_path)
        return saved
    except KeyError:
        for _, temp_path, _, _, _, _ in staged:
            remove_file_quietly(temp_path)
        for final_path in moved_paths:
            remove_file_quietly(final_path)
        delete_batch_dir(settings.data_dir, batch_id)
        raise
    except BaseException:
        for _, temp_path, _, _, _, _ in staged:
            remove_file_quietly(temp_path)
        for final_path in moved_paths:
            remove_file_quietly(final_path)
        raise


@router.post("", status_code=status.HTTP_201_CREATED)
def create_batch(request: Request, user_id: str = Depends(current_user_id)) -> dict[str, Any]:
    """Create a new upload batch owned by the signed-in user."""
    _, store = _deps(request)
    return store.create_batch(user_id)


@router.get("/{batch_id}")
def get_batch(batch_id: str, request: Request, user_id: str = Depends(current_user_id)) -> dict[str, Any]:
    """Return metadata for a user-owned upload batch."""
    _, store = _deps(request)
    return _require_batch(store, batch_id, user_id)


@router.delete("/{batch_id}")
def delete_batch(batch_id: str, request: Request, user_id: str = Depends(current_user_id)) -> dict[str, Any]:
    """Delete a user-owned batch and remove all its files from disk."""
    settings, store = _deps(request)
    if not store.delete_batch(batch_id, user_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Batch not found")
    delete_batch_dir(settings.data_dir, batch_id)
    store.scrub()
    store.log_activity(user_id, ACTION_DELETION, detail="upload batch")
    return {"deleted": True, "batch_id": batch_id}


@router.post("/{batch_id}/files", status_code=status.HTTP_201_CREATED, response_model=None)
async def add_batch_files(
    batch_id: str,
    request: Request,
    files: Annotated[list[UploadFile], File(...)],
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Stream and validate one or more PDF files into an existing batch."""
    settings, store = _deps(request)
    totals = await anyio.to_thread.run_sync(store.batch_totals, batch_id, user_id)
    if totals is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Batch not found")
    current_count, current_bytes = totals

    if not files:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="No files provided")

    if current_count + len(files) > settings.max_files_per_batch:
        return JSONResponse(
            status_code=status.HTTP_413_CONTENT_TOO_LARGE,
            content={"detail": f"Batch exceeds the maximum of {settings.max_files_per_batch} files"},
        )

    files_dir = batch_files_dir(settings.data_dir, batch_id)
    staged: list[tuple[str, Path, Path, str, int, str]] = []
    remaining_bytes = settings.max_batch_bytes - current_bytes

    try:
        for upload in files:
            display_name = sanitise_display_filename(upload.filename, default_ext=".pdf")
            file_id, temp_path, size_bytes, sha256 = await stream_pdf_to_temp(
                upload,
                files_dir,
                display_name=display_name,
                max_file_bytes=settings.max_file_bytes,
                max_remaining_batch_bytes=remaining_bytes,
            )
            final_path = batch_file_path(settings.data_dir, batch_id, file_id)
            staged.append((file_id, temp_path, final_path, display_name, size_bytes, sha256))
            remaining_bytes -= size_bytes
    except UploadValidationError as exc:
        for _, temp_path, _, _, _, _ in staged:
            remove_file_quietly(temp_path)
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
    finally:
        for upload in files:
            await upload.close()

    try:
        saved = await anyio.to_thread.run_sync(_commit_staged_files_sync, store, settings, batch_id, user_id, staged)
    except BatchLimitExceededError as exc:
        return JSONResponse(status_code=status.HTTP_413_CONTENT_TOO_LARGE, content={"detail": exc.detail})
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Batch not found") from exc
    return {"batch_id": batch_id, "added": saved}


@router.delete("/{batch_id}/files/{file_id}")
def remove_batch_file(
    batch_id: str,
    file_id: str,
    request: Request,
    user_id: str = Depends(current_user_id),
) -> dict[str, Any]:
    """Remove one uploaded PDF file from a user-owned batch and from disk."""
    settings, store = _deps(request)
    _require_batch(store, batch_id, user_id)
    removed = store.remove_batch_file(batch_id, user_id, file_id)
    if removed is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="File not found")
    remove_file_quietly(batch_file_path(settings.data_dir, batch_id, file_id))
    return {"deleted": True, "file_id": file_id}


async def _upload_list_impl(
    batch_id: str,
    request: Request,
    file: UploadFile,
    user_id: str,
) -> JSONResponse | dict[str, Any]:
    settings, store = _deps(request)
    await anyio.to_thread.run_sync(_require_batch, store, batch_id, user_id)
    display_name = sanitise_display_filename(file.filename, default_ext=".xlsx")
    list_dir = batch_dir(settings.data_dir, batch_id) / "list"

    try:
        temp_path, size_bytes, list_data = await stream_excel_list_to_temp(
            file,
            list_dir,
            display_name=display_name,
            max_file_bytes=settings.max_list_file_bytes,
            max_uncompressed_bytes=settings.max_list_uncompressed_bytes,
            max_list_names=settings.max_list_names,
        )
    except UploadValidationError as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
    finally:
        await file.close()

    def _commit_list_sync() -> dict[str, Any]:
        promote_temp_file(temp_path, batch_list_path(settings.data_dir, batch_id))
        return store.set_batch_list(batch_id, user_id, display_name=display_name, size_bytes=size_bytes)

    saved = await anyio.to_thread.run_sync(_commit_list_sync)
    return {
        "batch_id": batch_id,
        "list_file": saved,
        "listed_count": len(list_data.get("names") or []),
    }


@router.post("/{batch_id}/list", response_model=None)
async def upload_batch_list_post(
    batch_id: str,
    request: Request,
    file: Annotated[UploadFile, File(...)],
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Attach or replace an optional Excel input list on a batch."""
    return await _upload_list_impl(batch_id, request, file, user_id)


@router.put("/{batch_id}/list", response_model=None)
async def upload_batch_list_put(
    batch_id: str,
    request: Request,
    file: Annotated[UploadFile, File(...)],
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Attach or replace an optional Excel input list on a batch."""
    return await _upload_list_impl(batch_id, request, file, user_id)


@router.delete("/{batch_id}/list")
def remove_batch_list(
    batch_id: str,
    request: Request,
    user_id: str = Depends(current_user_id),
) -> dict[str, Any]:
    """Remove the optional Excel input list from a batch and from disk."""
    settings, store = _deps(request)
    _require_batch(store, batch_id, user_id)
    if not store.remove_batch_list(batch_id, user_id):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="List file not found")
    remove_file_quietly(batch_list_path(settings.data_dir, batch_id))
    return {"deleted": True, "batch_id": batch_id}


def _take_zip_list_sync(
    store: AppStore,
    settings: AppSettings,
    batch_id: str,
    user_id: str,
    excel_files: list[tuple[Path, str, int]],
    skipped: list[dict[str, str]],
) -> dict[str, Any]:
    """Use the one Excel file in a ZIP as the batch's file list; add to skipped, with why, any not used.

    A list the batch already has is kept, and with several Excel files none is used.
    """
    if not excel_files:
        return {}
    batch = store.get_batch(batch_id, user_id)
    if batch is None:
        raise KeyError(batch_id)
    reason = None
    if batch.get("list_file"):
        reason = "excel_list_already_added_so_kept"
    elif len(excel_files) > 1:
        reason = "several_excel_files_so_none_used"
    if reason is not None:
        skipped.extend({"name": name, "reason": reason} for _, name, _ in excel_files)
        return {}
    temp_path, name, size_bytes = excel_files[0]
    if size_bytes > settings.max_list_file_bytes:
        skipped.append({"name": name, "reason": "list file exceeds the size limit"})
        return {}
    try:
        list_data = _validate_and_read_excel_sync(
            temp_path,
            display_name=name,
            total_bytes=size_bytes,
            max_uncompressed_bytes=settings.max_list_uncompressed_bytes,
            max_list_names=settings.max_list_names,
        )
    except UploadValidationError as exc:
        skipped.append({"name": name, "reason": exc.detail.removeprefix(f"{name}: ")})
        return {}
    promote_temp_file(temp_path, batch_list_path(settings.data_dir, batch_id))
    saved = store.set_batch_list(batch_id, user_id, display_name=name, size_bytes=size_bytes)
    return {"list_file": saved, "listed_count": len(list_data.get("names") or [])}


@router.post("/{batch_id}/zip", status_code=status.HTTP_201_CREATED, response_model=None)
async def add_batch_zip(
    batch_id: str,
    request: Request,
    file: Annotated[UploadFile, File(...)],
    user_id: str = Depends(current_user_id),
) -> JSONResponse | dict[str, Any]:
    """Stream and validate a ZIP archive, adding valid PDF members and its one Excel file list to the batch."""
    settings, store = _deps(request)
    totals = await anyio.to_thread.run_sync(store.batch_totals, batch_id, user_id)
    if totals is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Batch not found")
    current_count, current_bytes = totals

    archive_name = sanitise_display_filename(file.filename, default_ext=".zip")
    files_dir = batch_files_dir(settings.data_dir, batch_id)
    remaining_bytes = settings.max_batch_bytes - current_bytes

    try:
        staged, skipped, excel_files = await stream_and_extract_zip(
            file,
            data_dir=settings.data_dir,
            batch_id=batch_id,
            files_dir=files_dir,
            archive_name=archive_name,
            current_file_count=current_count,
            remaining_batch_bytes=remaining_bytes,
            max_zip_file_bytes=settings.max_zip_file_bytes,
            max_files_per_batch=settings.max_files_per_batch,
            max_file_bytes=settings.max_file_bytes,
            max_entries=settings.max_zip_entries,
            max_uncompressed_bytes=settings.max_zip_uncompressed_bytes,
            max_compression_ratio=settings.max_zip_compression_ratio,
        )
    except UploadValidationError as exc:
        return JSONResponse(status_code=exc.status_code, content={"detail": exc.detail})
    finally:
        await file.close()

    try:
        saved = await anyio.to_thread.run_sync(_commit_staged_files_sync, store, settings, batch_id, user_id, staged)
        listed = await anyio.to_thread.run_sync(
            _take_zip_list_sync, store, settings, batch_id, user_id, excel_files, skipped
        )
    except BatchLimitExceededError as exc:
        return JSONResponse(status_code=status.HTTP_413_CONTENT_TOO_LARGE, content={"detail": exc.detail})
    except KeyError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Batch not found") from exc
    finally:
        for temp_path, _, _ in excel_files:  # the one used has already been moved
            remove_file_quietly(temp_path)
    return {"batch_id": batch_id, "added": saved, "skipped": skipped, **listed}


@router.get("/{batch_id}/precheck")
def precheck_batch(
    batch_id: str,
    request: Request,
    user_id: str = Depends(current_user_id),
) -> dict[str, Any]:
    """Run fast pre-check and rough time/cost estimate for a batch."""
    settings, store = _deps(request)
    batch = _require_batch(store, batch_id, user_id)
    prefs = request.app.state.run_manager.run_preferences()
    public = request.app.state.public
    result = run_batch_precheck(
        batch,
        settings=settings,
        model_profile=prefs.get("model_profile"),
        default_budget_usd=prefs.get("default_run_budget_usd") if public is None else public.run_budget_usd,
    )
    if public is not None:  # a recording is replayed, so the screen must not say a model will read the file
        result["sample_run"] = sample_for_batch(settings.data_dir / "batches" / batch_id) is not None
    return result
