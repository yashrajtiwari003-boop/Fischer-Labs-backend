import logging
import os
from typing import Optional
from dotenv import load_dotenv
from email_validator import EmailNotValidError, validate_email
from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, EmailStr, field_validator
from supabase import Client, create_client

from mailer import (
    get_active_provider,
    send_admin_contact_alert,
    send_contact_confirmation_email,
    send_waitlist_welcome_email,
)
from services.ai_assistant import (
    MAX_HISTORY_CHARS,
    MAX_HISTORY_TURNS,
    check_rate_limit,
    get_model_name,
    is_ai_configured,
    stream_ask_sse,
)

load_dotenv()
logging.basicConfig(level=logging.INFO)

app = FastAPI(title="Fischer Labs Backend API", version="1.0.0")

ALLOWED_ORIGINS = [
    origin.strip()
    for origin in os.getenv("ALLOWED_ORIGINS", "*").split(",")
    if origin.strip()
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=ALLOWED_ORIGINS,
    allow_credentials=False,
    allow_methods=["GET", "POST"],
    allow_headers=["*"],
)

SUPABASE_URL = os.getenv("SUPABASE_URL")
SUPABASE_KEY = os.getenv("SUPABASE_KEY")
supabase: Optional[Client] = (
    create_client(SUPABASE_URL, SUPABASE_KEY) if SUPABASE_URL and SUPABASE_KEY else None
)

DISPOSABLE_DOMAINS = {
    "tempmail.com",
    "temp-mail.org",
    "mailinator.com",
    "guerrillamail.com",
    "10minutemail.com",
    "yopmail.com",
    "sharklasers.com",
    "trashmail.com",
    "getnada.com",
    "dispostable.com",
}


def clean_and_validate_email(value: str) -> str:
    if not isinstance(value, str):
        raise ValueError("Email must be a text string.")

    cleaned = value.strip().lower()
    if not cleaned:
        raise ValueError("Email cannot be blank.")

    try:
        info = validate_email(cleaned, check_deliverability=True, timeout=5)
        cleaned = info.normalized.lower()
    except EmailNotValidError:
        raise ValueError("Please enter a valid, active email address.")

    domain = cleaned.split("@")[-1]
    if domain in DISPOSABLE_DOMAINS:
        raise ValueError("Temporary or disposable email addresses are not allowed.")

    return cleaned


class WaitlistUser(BaseModel):
    email: EmailStr

    @field_validator("email", mode="before")
    @classmethod
    def validate_waitlist_email(cls, value: str) -> str:
        return clean_and_validate_email(value)


class ContactMessage(BaseModel):
    name: str
    email: EmailStr
    message: str

    @field_validator("name", mode="before")
    @classmethod
    def validate_name(cls, value: str) -> str:
        if not isinstance(value, str):
            raise ValueError("Name must be a text string.")
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Name cannot be blank.")
        if len(cleaned) > 100:
            raise ValueError("Name cannot exceed 100 characters.")
        return cleaned

    @field_validator("email", mode="before")
    @classmethod
    def validate_contact_email(cls, value: str) -> str:
        return clean_and_validate_email(value)

    @field_validator("message", mode="before")
    @classmethod
    def validate_message(cls, value: str) -> str:
        if not isinstance(value, str):
            raise ValueError("Message must be a text string.")
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Message cannot be blank.")
        word_count = len(cleaned.split())
        if word_count > 500:
            raise ValueError(
                f"Message cannot exceed 500 words (currently {word_count} words)."
            )
        if len(cleaned) > 5000:
            raise ValueError("Message is too long (maximum 5,000 characters).")
        return cleaned


class AskRequest(BaseModel):
    message: str
    history: list[dict] = []

    @field_validator("message", mode="before")
    @classmethod
    def validate_ask_message(cls, value: str) -> str:
        if not isinstance(value, str):
            raise ValueError("Question must be a text string.")
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Please enter a question.")
        if len(cleaned) > 400:
            raise ValueError("Please keep your question under 400 characters.")
        return cleaned

    @field_validator("history", mode="before")
    @classmethod
    def validate_ask_history(cls, value):
        if value is None:
            return []
        if not isinstance(value, list):
            raise ValueError("History must be a list of messages.")
        cleaned_history = []
        for item in value[-(MAX_HISTORY_TURNS * 2):]:
            if not isinstance(item, dict):
                continue
            role = str(item.get("role", "")).strip().lower()
            if role not in ("user", "assistant"):
                continue
            raw_text = item.get("text")
            if raw_text is None:
                raw_text = item.get("content")
            if not isinstance(raw_text, str):
                continue
            text = raw_text.strip()
            if not text:
                continue
            if len(text) > MAX_HISTORY_CHARS:
                text = text[:MAX_HISTORY_CHARS]
            cleaned_history.append({"role": role, "text": text})
        return cleaned_history


def get_client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for", "")
    if forwarded:
        first = forwarded.split(",")[0].strip()
        if first:
            return first
    if request.client and request.client.host:
        return request.client.host
    return "unknown"


@app.get("/")
def home():
    return {"status": "online", "company": "Fischer Labs"}


@app.get("/health")
def health_check():
    return {
        "status": "healthy",
        "database_connected": supabase is not None,
        "email_provider": get_active_provider(),
        "ai_configured": is_ai_configured(),
        "ai_model": get_model_name(),
    }


@app.post("/api/ask")
def ask_fischer_labs(payload: AskRequest, request: Request):
    client_ip = get_client_ip(request)
    allowed, rate_msg = check_rate_limit(client_ip)
    if not allowed:
        raise HTTPException(status_code=429, detail=rate_msg)

    return StreamingResponse(
        stream_ask_sse(payload.message, payload.history),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@app.get("/api/app-status")
def get_app_status():
    return {
        "app_name": "CamScore by Fischer Labs",
        "status": "coming_soon",
        "version": "v1.0.0",
        "android_download_url": None,
        "ios_download_url": None,
    }


@app.post("/api/waitlist")
def join_waitlist(user: WaitlistUser, background_tasks: BackgroundTasks):
    if not supabase:
        raise HTTPException(status_code=503, detail="Database not configured yet.")
    try:
        supabase.table("waitlist").insert({"email": user.email}).execute()
        background_tasks.add_task(send_waitlist_welcome_email, user.email)
        return {
            "success": True,
            "message": "You have been added to the Fischer Labs early access list!",
        }
    except Exception:
        raise HTTPException(
            status_code=400,
            detail="Could not save email. It may already be registered.",
        )


@app.post("/api/contact")
def submit_contact(data: ContactMessage, background_tasks: BackgroundTasks):
    if not supabase:
        raise HTTPException(status_code=503, detail="Database not configured yet.")
    try:
        supabase.table("contacts").insert({
            "name": data.name,
            "email": data.email,
            "message": data.message,
        }).execute()
        background_tasks.add_task(
            send_contact_confirmation_email, data.name, data.email, data.message
        )
        background_tasks.add_task(
            send_admin_contact_alert, data.name, data.email, data.message
        )
        return {
            "success": True,
            "message": f"Thank you {data.name}, our team has received your message.",
        }
    except Exception:
        raise HTTPException(
            status_code=500,
            detail="Failed to submit message. Please try again.",
        )


@app.get("/api/verify/{cert_id}")
def verify_certificate(cert_id: str):
    return {
        "cert_id": cert_id,
        "status": "coming_soon",
        "message": "QR certificate verification goes live with CamScore v1.0.",
    }


@app.get("/api/keep-alive")
def keep_database_awake():
    if not supabase:
        raise HTTPException(status_code=503, detail="Database not configured.")
    try:
        supabase.table("waitlist").select("id").limit(1).execute()
        return {"status": "awake"}
    except Exception:
        raise HTTPException(status_code=500, detail="Database ping failed.")
