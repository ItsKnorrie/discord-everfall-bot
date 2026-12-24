import json
import os
import firebase_admin
from firebase_admin import credentials, firestore

PROJECT_ID = "everfall-bot"
COLLECTION = "bot_state"
DOC_ID = "everfall_config"


def init_firestore():
    if firebase_admin._apps:
        return firestore.client()

    raw = os.getenv("FIREBASE_SERVICE_ACCOUNT_JSON", "").strip()
    if not raw:
        return None

    info = json.loads(raw)
    cred = credentials.Certificate(info)
    firebase_admin.initialize_app(cred, {"projectId": info.get("project_id") or PROJECT_ID})
    return firestore.client()


def load_remote_config(default_config: dict) -> dict | None:
    db = init_firestore()
    if db is None:
        return None

    doc = db.collection(COLLECTION).document(DOC_ID).get()
    if not doc.exists:
        data = json.loads(json.dumps(default_config))
        save_remote_config(data)
        return data

    data = doc.to_dict() or {}
    for k, v in default_config.items():
        data.setdefault(k, json.loads(json.dumps(v)))
    return data


def save_remote_config(data: dict) -> bool:
    db = init_firestore()
    if db is None:
        return False

    db.collection(COLLECTION).document(DOC_ID).set(data)
    return True
