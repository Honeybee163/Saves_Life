# Push notifications - setup (3 steps)

1. `pip install -r requirements.txt`  (adds pywebpush)
2. `python manage.py migrate`  and  `python manage.py generate_vapid_keys`
   Copy the 3 printed lines (VAPID_PUBLIC_KEY, VAPID_PRIVATE_KEY, VAPID_CLAIM_EMAIL)
   into `.env` AND Vercel -> Settings -> Environment Variables. Redeploy.
   Run it only ONCE - changing keys later disables every phone's subscription.
3. Open the site (HTTPS), log in, tap "Enable notifications", allow it.

Who gets what: see DONOR/views/notifications.py (each email also sends a push).
Tests: `python manage.py test DONOR.test_push`
