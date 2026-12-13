import base64
import os

os.environ.setdefault("TG_API_ID", "1")
os.environ.setdefault("TG_API_HASH", "x")
os.environ.setdefault("TG_SESSION", "x")
os.environ.setdefault("API_KEYS", "readkey,cardkey:card")
os.environ.setdefault("SECRET_KEY", base64.b64encode(b"k" * 32).decode())
