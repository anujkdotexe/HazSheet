"""Serve the web app on this computer with a scripted model, for the made-up demo sheet only.

No model, key or network is used: every run gets the replies in examples/sds_demo/replies.json, so another file
will not be read properly. The password below is for this loopback demo and must never be used on a server.

    python -m tools.demo_app            the private app, with a password
    python -m tools.demo_app --public   the public homepage and visitor demo, as the deployed site behaves
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import replace
from pathlib import Path

import uvicorn

from app.api import create_app
from app.api.settings import load_app_settings
from app.api.store import AppStore
from sds_core.runtime.model import FakeModel
from sds_core.runtime.store.app_accounts import ROLE_ADMIN

ROOT = Path(__file__).resolve().parent.parent
DEMO_USER = "owner"
DEMO_PASSWORD = "local-demo-only"


def _model() -> FakeModel:
    replies = json.loads((ROOT / "examples" / "sds_demo" / "replies.json").read_text(encoding="utf-8"))
    model = FakeModel([json.dumps(reply) for reply in replies], model_name="scripted-demo")
    if "--public" in sys.argv:  # the public site keeps a monthly cap, which needs a priced model and a ledger
        model.model_name = "gemini-3.8-flash"
        model.ledger_path = ROOT / "data" / "demo_app" / "ledger.jsonl"
    return model


def main() -> None:
    os.chdir(ROOT)
    settings = replace(load_app_settings(), data_dir=ROOT / "data" / "demo_app")
    settings = replace(settings, port=int(os.environ.get("PORT") or settings.port))
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    if "--public" in sys.argv:
        os.environ["HAZSHEET_PUBLIC"] = "1"
        os.environ["HAZSHEET_PUBLIC_HOST"] = f"localhost:{settings.port}"
    with AppStore(settings.data_dir / "app.sqlite") as store:
        if store.get_account(DEMO_USER) is None:
            store.set_password(DEMO_USER, DEMO_PASSWORD)
            store.set_active(DEMO_USER, True)
            store.set_role(DEMO_USER, ROLE_ADMIN)
    print(f"Demo app (scripted model) at http://127.0.0.1:{settings.port}", flush=True)
    uvicorn.run(create_app(settings, model_factory=_model), host="127.0.0.1", port=settings.port, log_level="warning")


if __name__ == "__main__":
    main()
