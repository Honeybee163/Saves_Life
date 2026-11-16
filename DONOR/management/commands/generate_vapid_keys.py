"""
python manage.py generate_vapid_keys

Prints a VAPID key pair for browser push notifications. Run it ONCE, copy the
lines into .env and into Vercel -> Settings -> Environment Variables, then
redeploy. Keep VAPID_PRIVATE_KEY secret; never change the keys later (every
phone would have to enable notifications again).
"""
import base64

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from django.core.management.base import BaseCommand


def _b64url(raw):
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode()


class Command(BaseCommand):
    help = "Generate VAPID keys for browser push notifications."

    def handle(self, *args, **options):
        key = ec.generate_private_key(ec.SECP256R1())
        private_raw = key.private_numbers().private_value.to_bytes(32, "big")
        public_raw = key.public_key().public_bytes(
            serialization.Encoding.X962,
            serialization.PublicFormat.UncompressedPoint,
        )
        self.stdout.write("Add these to .env and to Vercel environment variables:\n")
        self.stdout.write(f"VAPID_PUBLIC_KEY={_b64url(public_raw)}")
        self.stdout.write(f"VAPID_PRIVATE_KEY={_b64url(private_raw)}")
        self.stdout.write("VAPID_CLAIM_EMAIL=mailto:youraddress@gmail.com")
