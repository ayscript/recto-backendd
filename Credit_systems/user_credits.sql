-- Create a table for user credits
CREATE TABLE public.user_credits (
  -- Use the Auth ID as the primary key
  id UUID REFERENCES auth.users(id) ON DELETE CASCADE PRIMARY KEY,
  
  -- The current credit balance
  amount INTEGER DEFAULT 5 CHECK (amount >= 0),
  
  -- Keep track of when they last topped up or used credits
  updated_at TIMESTAMP WITH TIME ZONE DEFAULT timezone('utc'::text, now()) NOT NULL
);

-- Enable Row Level Security (RLS)
ALTER TABLE public.user_credits ENABLE ROW LEVEL SECURITY;

-- Policy: Users can view their own credits
CREATE POLICY "Users can view their own credits" 
ON public.user_credits FOR SELECT 
USING (auth.uid() = id);

-- Note: Updates should typically happen via Service Role (Backend) 
-- to prevent users from manually editing their credit count.