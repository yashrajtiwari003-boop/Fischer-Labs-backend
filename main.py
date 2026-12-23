import os
from typing import Optional
from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, EmailStr
from supabase import create_client, Client

load_dotenv()

app = FastAPI(title="Fischer Labs Backend API", version="1.0.0")

ALLOWED_ORIGINS = os.getenv("ALLOWED_ORIGINS", "*").split(",")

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


class WaitlistUser(BaseModel):
    email: EmailStr


class ContactMessage(BaseModel):
    name: str
    email: EmailStr
    message: str


@app.get("/")
def home():
    return {"status": "online", "company": "Fischer Labs"}


@app.get("/health")
def health_check():
    return {"status": "healthy", "database_connected": supabase is not None}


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
def join_waitlist(user: WaitlistUser):
    if not supabase:
        raise HTTPException(status_code=503, detail="Database not configured yet.")
    try:
        supabase.table("waitlist").insert({"email": user.email}).execute()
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
def submit_contact(data: ContactMessage):
    if not supabase:
        raise HTTPException(status_code=503, detail="Database not configured yet.")
    try:
        supabase.table("contacts").insert({
            "name": data.name.strip(),
            "email": data.email,
            "message": data.message.strip(),
        }).execute()
        return {
            "success": True,
            "message": f"Thank you {data.name.strip()}, our team has received your message.",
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
    supabase.table("waitlist").select("id").limit(1).execute()
    return {"status": "awake"}
