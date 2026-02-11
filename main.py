import hashlib
import hmac
import json
import os
from typing import Annotated

from supabase import create_client
from auth import get_current_user
from database import supabase, supabase_admin
from typing_extensions import TypedDict

from fastapi import Depends, FastAPI, HTTPException, Header, Request
from fastapi.middleware.cors import CORSMiddleware
from dotenv import load_dotenv

load_dotenv()
from fastapi import FastAPI
from pydantic import BaseModel, EmailStr
from agent.chatbot import (
    chat_with_agent,
    get_conversation_history,
    get_all_user_sessions,
    connection,
)


app = FastAPI()
# Defining the class the backend receives and sends


class ChatRequest(BaseModel):
    session_id: str
    message: str


class ChatResponse(BaseModel):
    user_id: str
    session_id: str
    response: str


# --- 3. FASTAPI APP ---

app = FastAPI(title="Recto AI Backend")

origins = [
    "http://localhost:3000",  # React default port
    "http://localhost:5173",  # React default port
    "http://127.0.0.1:3000",
    "https://recto-app.netlify.app/",  # Deployed frontend URL
    "https://recto.pxxl.click",  # Deployed frontend URL
]

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],  # Allowed domains
    allow_credentials=True,  # Allow cookies/auth headers
    allow_methods=["*"],  # Allow all HTTP methods (GET, POST, etc.)
    allow_headers=["*"],  # Allow all headers
)


@app.get("/health")
def health_check():
    return {"message": "System is in good condition"}


@app.post("/chat")
async def chats(request: ChatRequest, user=Depends(get_current_user)):
    # Cost per generation (e.g., 1 credit)
    COST = 1
    response = supabase.rpc(
        "deduct_credits", {"user_id": user.user.id, "cost": COST}
    ).execute()

    result = response.data

    if not result or not result.get("success"):
        # STOP HERE if they are broke
        raise HTTPException(
            status_code=402,  # Payment Required
            detail=f"Insufficient credits. Balance: {result.get('balance', 0)}",
        )
    try:

        reply = chat_with_agent(
            user_id=user.user.id,
            session_id=request.session_id,
            message=request.message,
        )
        return ChatResponse(
            user_id=user.user.id, session_id=request.session_id, response=reply
        )
    except Exception as e:
        # It's helpful to print the error to console for debugging
        print(f"Generation failed: {e}. Refunding user...")
        supabase.rpc('increment_credits', {
            'user_id': user.id, 
            'credit_amount': COST
        }).execute()
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/history/{session_id}")
async def get_history(session_id: str, user=Depends(get_current_user)):
    user_id = user.user.id
    # Call the agent function
    history = get_conversation_history(user_id, session_id)

    return {"conversation": history}


@app.get("/sessions")
def get_sessions_per_user(user=Depends(get_current_user)):
    """
    Get all sessions peculiar to each user
    """
    user_id = user.user.id
    sessions = get_all_user_sessions(user_id)
    return {"user_id": user_id, "sessions": sessions}


@app.delete("/session/delete/{session_id}")
async def delete_session(session_id: str, user=Depends(get_current_user)):
    """
    Delete all stored checkpoints for a given user session.
    """
    try:
        user_id = user.user.id
        unique_id = f"{user_id}: {session_id}"
        cursor = connection.cursor()
        cursor.execute(
            """
            DELETE FROM checkpoints
            WHERE thread_id = %s
            """,
            (unique_id,),
        )
        cursor.close()
        return {"message": "Session deleted", "session_id": session_id}
    except Exception as e:
        print(f"Error deleting session: {e}")
        raise HTTPException(status_code=500, detail=str(e))


# Authentication


class SignupSchema(BaseModel):
    """Schema for the user signup request body."""

    email: EmailStr
    password: str
    display_name: str


class LoginSchema(BaseModel):
    """Schema for the user signup request body."""

    email: EmailStr
    password: str


@app.post("/signup")
def signup(payload: SignupSchema):
    try:
        res = supabase.auth.sign_up(
            {
                "email": payload.email,
                "password": payload.password,
                "options": {"data": {"display_name": payload.display_name}},
            }
        )
        if res.user is None:
            raise HTTPException(status_code=400, detail="Signup failed")
        return {"message": "User created", "user": res.user}
    except Exception as e:
        print(e)
        raise HTTPException(status_code=401, detail=str(e))


@app.post("/login")
def login(payload: LoginSchema):
    try:
        res = supabase.auth.sign_in_with_password(
            {"email": payload.email, "password": payload.password}
        )
        return {"access_token": res.session.access_token, "token_type": "bearer"}
    except Exception as e:
        print(e)
        raise HTTPException(status_code=401, detail=str(e))


@app.get("/get_profile")
def get_user_details(user=Depends(get_current_user)):
    # 'user' is the object returned by supabase.auth.get_user(token)

    return {
        "id": user.user.id,
        "email": user.user.email,
        "created_at": user.user.created_at,
        "last_sign_in": user.user.last_sign_in_at,
        "metadata": user.user.user_metadata,  # Contains custom fields like 'display_name'
    }


# Payments Webhook
PAYSTACK_SECRET_KEY = "sk_test_ff704bf53a074fbeb8561f523f3d4f55da76111c"  # Get this from Paystack Dashboard


@app.post("/webhook/paystack")
async def paystack_webhook(request: Request, x_paystack_signature: str = Header(None)):
    print("----- WEBHOOK RECEIVED -----")
    print("Headers:", request.headers)
    # 1. Get raw body for verification
    body = await request.body()
    print("Raw Body:", body)

    # 2. Verify Signature (Security)
    hash = hmac.new(
        PAYSTACK_SECRET_KEY.encode("utf-8"), msg=body, digestmod=hashlib.sha512
    ).hexdigest()

    if hash != x_paystack_signature:
        raise HTTPException(status_code=401, detail="Invalid signature")

    # 3. Process the event
    data = json.loads(body)

    if data["event"] == "charge.success":
        user_email = data["data"]["customer"]["email"]
        amount_paid = data["data"]["amount"]  # In Kobo (e.g., 250000 for ₦2500)
        print("Amount Paid: " + str(amount_paid))

        # Define credit mapping (Example: ₦2500 = 20 credits)
        amount_naira = amount_paid / 100
        credits_to_add = 0

        # --- 1. Check Fixed Plans first (Exact Matches) ---
        if amount_paid == 75000:  # ₦750
            credits_to_add = 5
        elif amount_paid == 150000:  # ₦1,500
            credits_to_add = 10
        elif amount_paid == 250000:  # ₦2,500
            credits_to_add = 20
        elif amount_paid == 500000:  # ₦5,000
            credits_to_add = 40
        elif amount_paid == 1000000:  # ₦10,000
            credits_to_add = 100

        # --- 2. Handle Custom Amounts (Dynamic Calculation) ---
        else:
            # We work backwards from the cheapest rate to the most expensive

            # Scenario A: Bulk (100+ credits at ₦100/credit)
            # 100 credits * 100 naira = 10,000 naira
            if amount_naira >= 10000:
                credits_to_add = int(amount_naira / 100)

            # Scenario B: Mid-range (20-99 credits at ₦125/credit)
            # 20 credits * 125 naira = 2,500 naira
            elif amount_naira >= 2500:
                credits_to_add = int(amount_naira / 125)

            # Scenario C: Small (5-19 credits at ₦150/credit)
            # Minimum 5 credits * 150 naira = 750 naira
            else:
                credits_to_add = int(amount_naira / 150)

        # Safety Check: Ensure they didn't pay too little (e.g. ₦100)
        if credits_to_add < 5:
            print(f"⚠️ Payment of ₦{amount_naira} was too low for minimum credits.")
            # Optional: You could choose to give them 0 or floor it to 5 if close enough

        print(credits_to_add)

        if credits_to_add > 0:
            # 4. Update Supabase
            # We use the email to find the user since Paystack returns it
            # Better: Pass 'user_id' in Paystack 'metadata' during initialization
            metadata = data["data"].get("metadata", {})
            user_id = None

            if "custom_fields" in metadata:
                for field in metadata["custom_fields"]:
                    if field.get("variable_name") == "user_id":
                        user_id = field.get("value")
                        break

            # 4. Fallback: Check if it was sent as a direct key (just in case)
            if not user_id:
                user_id = metadata.get("user_id")

            print(user_id)

            if user_id:
                print(f"Attempting to credit User: {user_id}")

            supabase_admin.rpc(
                "increment_credits",
                {"user_id": user_id, "credit_amount": credits_to_add},
            ).execute()

    return {"status": "success"}


# --- 4. RUNNER (For debugging) ---
if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
