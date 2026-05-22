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
    response: dict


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
PAYSTACK_SECRET_KEY = os.getenv("PAYSTACK_SECRET_KEY")  # Get this from Paystack Dashboard


@app.post("/webhook/paystack")
async def paystack_webhook(
    request: Request, 
    # Use alias to ensure we catch the header correctly
    x_paystack_signature: str = Header(default=None, alias="x-paystack-signature")
):
    try:
        print("----- WEBHOOK RECEIVED -----")
        
        # 1. READ RAW BODY
        body = await request.body()
        
        # 2. VERIFY SIGNATURE
        if not PAYSTACK_SECRET_KEY:
             print("❌ Error: PAYSTACK_SECRET_KEY is missing from environment variables.")
             raise HTTPException(status_code=500, detail="Server Configuration Error")

        # Create hash (avoid using variable name 'hash' as it shadows python built-in)
        computed_hash = hmac.new(
            PAYSTACK_SECRET_KEY.encode("utf-8"), 
            msg=body, 
            digestmod=hashlib.sha512
        ).hexdigest()

        if computed_hash != x_paystack_signature:
            print(f"❌ Signature Mismatch! \nExpected: {computed_hash} \nReceived: {x_paystack_signature}")
            raise HTTPException(status_code=401, detail="Invalid signature")

        print("✅ Signature Verified. Processing...")

        # 3. PARSE DATA
        data = json.loads(body)

        if data["event"] == "charge.success":
            user_email = data["data"]["customer"]["email"]
            amount_paid = data["data"]["amount"] 
            
            # --- CREDIT LOGIC ---
            amount_naira = amount_paid / 100
            credits_to_add = 0

            # Exact Matches
            if amount_paid == 75000: credits_to_add = 5
            elif amount_paid == 150000: credits_to_add = 10
            elif amount_paid == 250000: credits_to_add = 20
            elif amount_paid == 500000: credits_to_add = 40
            elif amount_paid == 1000000: credits_to_add = 100
            # Dynamic Calculation
            else:
                if amount_naira >= 10000: credits_to_add = int(amount_naira / 100)
                elif amount_naira >= 2500: credits_to_add = int(amount_naira / 125)
                else: credits_to_add = int(amount_naira / 150)

            print(f"💰 Amount: ₦{amount_naira} -> Credits: {credits_to_add}")

            if credits_to_add > 0:
                # --- EXTRACT USER_ID ---
                metadata = data["data"].get("metadata", {})
                user_id = None

                # Check custom_fields (Legacy/Paystack UI)
                if "custom_fields" in metadata:
                    for field in metadata["custom_fields"]:
                        if field.get("variable_name") == "user_id":
                            user_id = field.get("value")
                            break
                
                # Check direct key (Modern/JS)
                if not user_id:
                    user_id = metadata.get("user_id")

                if not user_id:
                    print(f"⚠️ Payment successful but NO user_id found in metadata. Email: {user_email}")
                    # You might want to log this to a 'failed_credits' table to fix manually later
                    return {"status": "success", "message": "No user_id found"}

                print(f"🔄 Crediting User: {user_id}")

                # --- UPDATE DB (Supabase) ---
                # Added try/except specifically for DB call
                try:
                    response = supabase_admin.rpc(
                        "increment_credits",
                        {"user_id": user_id, "credit_amount": credits_to_add},
                    ).execute()
                    print("✅ Database Updated Successfully")
                except Exception as db_error:
                    print(f"❌ Database Error: {str(db_error)}")
                    # We still return success to Paystack so they stop retrying, 
                    # but you should have error logging here (Sentry, etc.)
                    return {"status": "success", "message": "Database error"}

        return {"status": "success"}

    except Exception as e:
        print(f"❌ CRITICAL ERROR: {str(e)}")
        # If it's a code error, we return 500 so Paystack retries later
        raise HTTPException(status_code=500, detail=str(e))


# --- 4. RUNNER (For debugging) ---
if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=int(os.environ.get("PORT", 8000)))
