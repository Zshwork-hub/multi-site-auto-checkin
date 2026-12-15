"""本机绘图，单次验证。内存只保留有时限、绑定来源的答案。"""
import base64
import io
import secrets
import time
from threading import Lock

from PIL import Image, ImageDraw, ImageFont

from backend.core import protection as guard


class Captchas:
    def __init__(self):
        self.lock = Lock()
        self.pending = {}

    def issue(self, store, source):
        with store._connection() as db:
            db.execute("BEGIN IMMEDIATE")
            guard.check_open(db)
            if guard.count(db, 'ban:' + source):
                raise guard.Limited("注册尝试过多，请稍后再试")
            if not guard.hit(db, "images:" + source, 8, 60) or not guard.hit(db, "images", 90, 60):
                raise guard.Limited("验证码请求频繁，请一分钟后重试")
        answer = "".join(secrets.choice("23456789ABCDEFGHJKMNPQRSTUVWXYZ") for _ in range(5))
        token = secrets.token_urlsafe(24)
        now = time.monotonic()
        with self.lock:
            self.pending = {k: v for k, v in self.pending.items() if v[0] > now}
            self.pending[token] = (now + 120, source, answer)
        image = Image.new("RGB", (172, 54), "#edf5ef")
        pen = ImageDraw.Draw(image)
        font = ImageFont.load_default(size=32)
        for i, letter in enumerate(answer):
            pen.text((9 + i*32, 3 + secrets.randbelow(10)), letter, font=font, fill="#164d42")
        for _ in range(4):
            pen.line((0, secrets.randbelow(54), 172, secrets.randbelow(54)), fill="#84aa9a")
        stream = io.BytesIO()
        image.save(stream, "PNG")
        return {"id": token, "image": base64.b64encode(stream.getvalue()).decode()}

    def verify(self, token, answer, source):
        with self.lock:
            entry = self.pending.pop(token, None)
        return bool(entry and entry[0] > time.monotonic() and entry[1] == source
                    and answer.isascii() and secrets.compare_digest(entry[2], answer.strip().upper()))
