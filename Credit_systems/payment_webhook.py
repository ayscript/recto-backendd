import hmac
import hashlib
import json
from fastapi import FastAPI, Request, Header, HTTPException
from supabase import create_client

app = FastAPI()

PAYSTACK_SECRET_KEY = "sk_live_xxxx" # Get this from Paystack Dashboard
supabase = create_client("YOUR_SUPABASE_URL", "YOUR_SUPABASE_SERVICE_KEY")

@app.post("/webhook/paystack")
async def paystack_webhook(request: Request, x_paystack_signature: str = Header(None)):
    # 1. Get raw body for verification
    body = await request.body()
    
    # 2. Verify Signature (Security)
    hash = hmac.new(
        PAYSTACK_SECRET_KEY.encode('utf-8'), 
        msg=body, 
        digestmod=hashlib.sha512
    ).hexdigest()

    if hash != x_paystack_signature:
        raise HTTPException(status_code=401, detail="Invalid signature")

    # 3. Process the event
    data = json.loads(body)
    
    if data['event'] == 'charge.success':
        user_email = data['data']['customer']['email']
        amount_paid = data['data']['amount'] # In Kobo (e.g., 250000 for ₦2500)
        
        # Define credit mapping (Example: ₦2500 = 20 credits)
        credits_to_add = 0
        if amount_paid == 250000: credits_to_add = 20
        elif amount_paid == 500000: credits_to_add = 50
        
        if credits_to_add > 0:
            # 4. Update Supabase
            # We use the email to find the user since Paystack returns it
            # Better: Pass 'user_id' in Paystack 'metadata' during initialization
            user_id = data['data']['metadata'].get('user_id')
            
            supabase.rpc('increment_credits', {
                'user_id': user_id, 
                'credit_amount': credits_to_add
            }).execute()

    return {"status": "success"}