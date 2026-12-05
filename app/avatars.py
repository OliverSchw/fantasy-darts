"""Profilbilder: hochgeladenes Bild prüfen, quadratisch zuschneiden, verkleinern und speichern.

Das Bild wird immer neu kodiert. Dadurch landen nur echte, kleine Bilder in der DB, und
Metadaten (z. B. GPS-Position aus Handyfotos) werden entfernt.
"""

import time
from io import BytesIO

from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy.orm import Session

from . import models

SIZE = 512
FULL_MAX = 1600  # ganzes Bild (Profil antippen): längste Seite höchstens so groß, nicht zugeschnitten
MAX_UPLOAD = 5 * 1024 * 1024  # Bytes; Vercel nimmt ohnehin höchstens ~4.5 MB pro Anfrage an
MAX_PIXELS = 40_000_000  # Schutz gegen "Dekompressionsbomben"


class AvatarError(ValueError):
    pass


def _webp(img: Image.Image) -> bytes:
    """Transparenz auf weißen Hintergrund legen und als WebP speichern."""
    flat = Image.new("RGB", img.size, (255, 255, 255))
    flat.paste(img, mask=img.getchannel("A"))
    out = BytesIO()
    flat.save(out, "WEBP", quality=82, method=4)
    return out.getvalue()


def process_images(data: bytes) -> tuple[bytes, bytes]:
    """(quadratisch zugeschnitten für die runden Bilder, ganzes Bild verkleinert)."""
    if not data:
        raise AvatarError("Please choose an image.")
    if len(data) > MAX_UPLOAD:
        raise AvatarError("The image is too large (max. 5 MB).")
    try:
        with Image.open(BytesIO(data)) as img:
            if img.width * img.height > MAX_PIXELS:
                raise AvatarError("The image has too many pixels.")
            img = ImageOps.exif_transpose(img).convert("RGBA")  # Handyfotos richtig herum drehen
            square = ImageOps.fit(img, (SIZE, SIZE), Image.Resampling.LANCZOS)
            full = img.copy()
            full.thumbnail((FULL_MAX, FULL_MAX), Image.Resampling.LANCZOS)
    except AvatarError:
        raise
    except (UnidentifiedImageError, OSError, ValueError, Image.DecompressionBombError):
        raise AvatarError("This file is not a supported image (JPEG, PNG, WebP or GIF).") from None
    return _webp(square), _webp(full)


def process_image(data: bytes) -> bytes:
    return process_images(data)[0]


def save_avatar(db: Session, user: models.User, data: bytes) -> None:
    """Prüft und speichert das Bild. Wirft AvatarError mit einer Meldung für den User."""
    image, full = process_images(data)
    avatar = db.get(models.Avatar, user.id) or models.Avatar(user_id=user.id)
    avatar.image, avatar.full = image, full
    avatar.updated_at = models._now()
    db.add(avatar)
    # Zeitstempel statt Zähler: nach Löschen + neuem Upload bekommt das Bild trotzdem eine neue URL
    user.avatar_version = max(int(time.time()), (user.avatar_version or 0) + 1)
    db.commit()


def delete_avatar(db: Session, user: models.User) -> None:
    avatar = db.get(models.Avatar, user.id)
    if avatar is not None:
        db.delete(avatar)
    user.avatar_version = None
    db.commit()
