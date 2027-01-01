"""Plain data for the archive and for one record being matched."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import date
from typing import Any, Self

from ..extract.fields import PRODUCT_NUMBER_TYPE

_ADDRESS_PARTS = ("street", "city", "postcode", "country")
_DATE_RE = re.compile(r"(\d{2})/(\d{2})/(\d{4})")


@dataclass(frozen=True)
class Address:
    """One current or former address of a company."""

    street: str = ""
    city: str = ""
    postcode: str = ""
    country: str = ""


@dataclass
class Company:
    """A company in the archive."""

    company_id: str
    name: str
    website: str = ""
    email_domains: list[str] = field(default_factory=list)
    phones: list[str] = field(default_factory=list)
    addresses: list[Address] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Self:
        addresses = [Address(**{k: a.get(k, "") for k in _ADDRESS_PARTS}) for a in data.get("addresses", [])]
        return cls(**{**data, "addresses": addresses})

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Product:
    """A product in the archive."""

    product_id: str
    name: str
    article_numbers: list[str] = field(default_factory=list)
    company_ids: list[str] = field(default_factory=list)
    is_kit: bool = False
    parts: list[str] = field(default_factory=list)  # the products listed under a kit entry
    manufacturer_ids: list[str] = field(default_factory=list)  # of company_ids; empty when roles are unknown

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Self:
        return cls(**data)

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Revision:
    """One filed version of a document. Dates are MM/DD/YYYY or empty."""

    revision_date: str = ""
    version: str = ""
    file_name: str = ""
    content_key: str = ""  # hash of the file and its page range, empty for seed entries
    company_ids: list[str] = field(default_factory=list)
    component_ids: list[str] = field(default_factory=list)  # the documents a kit revision holds
    cover_pages: list[int] = field(default_factory=list)  # kit cover pages that stay with the kit document


@dataclass
class Document:
    """A document in the archive: one ID, one or more revisions."""

    document_id: str
    product_id: str
    sds_numbers: list[str] = field(default_factory=list)
    jurisdiction: str = ""
    language: str = ""
    revisions: list[Revision] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Self:
        return cls(**{**data, "revisions": [Revision(**r) for r in data.get("revisions", [])]})

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class Snapshot:
    """Everything one owner can see in the archive, at one change number."""

    companies: dict[str, Company]
    products: dict[str, Product]
    documents: dict[str, Document]
    change: int = 0


@dataclass
class Incoming:
    """The values of an extracted record that referencing and matching use."""

    title: str = ""
    article_numbers: list[str] = field(default_factory=list)
    sds_numbers: list[str] = field(default_factory=list)
    company_names: list[str] = field(default_factory=list)  # every printed manufacturer and supplier
    manufacturer_names: list[str] = field(default_factory=list)
    jurisdiction: str = ""
    language: str = ""
    revision_date: str = ""
    version: str = ""
    file_name: str = ""
    content_key: str = ""
    is_kit: bool = False
    parts: list[str] = field(default_factory=list)  # a kit record's part names
    component_ids: list[str] = field(default_factory=list)  # the documents its parts are filed under
    cover_pages: list[int] = field(default_factory=list)
    sibling_ids: list[str] = field(default_factory=list)  # documents of the other parts of a part's kit


def parse_date(text: str) -> date | None:
    """A MM/DD/YYYY date, or None."""
    found = _DATE_RE.fullmatch(text or "")
    if found is None:
        return None
    month, day, year = (int(part) for part in found.groups())
    try:
        return date(year, month, day)
    except ValueError:
        return None


def latest_revision(document: Document) -> Revision | None:
    """The revision with the newest revision date, or None when no revision has a date."""
    dated = [(parse_date(r.revision_date), r) for r in document.revisions]
    dated = [(d, r) for d, r in dated if d is not None]
    return max(dated, key=lambda item: item[0])[1] if dated else None


def _values(items: Any) -> list[str]:
    out: list[str] = []
    for item in items or []:
        text = str((item or {}).get("value") or "").strip()
        if text and text not in out:
            out.append(text)
    return out


def _value(item: Any) -> str:
    return str((item or {}).get("value") or "").strip()


def incoming_from_record(record: dict[str, Any], *, file_name: str = "", content_key: str = "") -> Incoming:
    """Read the matching values from an SdsRecord dict. An assigned revision date is never used."""
    revision = record.get("revision_date") or {}
    revision_date = "" if revision.get("basis") == "assigned" else _value(revision)
    if parse_date(revision_date) is None:
        revision_date = ""
    product_numbers = [
        n.get("value") for n in record.get("numbers") or [] if n.get("type") == PRODUCT_NUMBER_TYPE
    ]
    return Incoming(
        title=_value(record.get("title")),
        article_numbers=_values(product_numbers),
        sds_numbers=_values(record.get("sds_identifiers")),
        company_names=_values([*(record.get("manufacturers") or []), *(record.get("suppliers") or [])]),
        manufacturer_names=_values(record.get("manufacturers")),
        jurisdiction=_value(record.get("jurisdiction")),
        language=", ".join(_values(record.get("languages"))),
        revision_date=revision_date,
        version=_value(record.get("version_number")),
        file_name=file_name,
        content_key=content_key,
        is_kit=record.get("container") == "Kit" and record.get("kit_role") != "Component",
    )
