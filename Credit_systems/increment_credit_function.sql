CREATE OR REPLACE FUNCTION increment_credits(user_id UUID, credit_amount INT)
RETURNS void AS $$
BEGIN
  UPDATE public.user_credits
  SET amount = amount + credit_amount,
      updated_at = now()
  WHERE id = user_id;
END;
$$ LANGUAGE plpgsql;