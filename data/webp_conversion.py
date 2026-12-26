"""WebP encoding shared by dataset conversion and original-image restoration."""
import os

from PIL import Image, ImageOps

from dataset_files import JPEG_EXTENSIONS


MAX_EDGE = 3000


def prepare_webp(source):
    """Orient and flatten one still image without silently discarding frames."""
    if getattr(source, 'n_frames', 1) != 1:
        raise ValueError('Multi-frame image skipped to preserve all frames')
    image = ImageOps.exif_transpose(source)
    if 'A' in image.getbands() or 'transparency' in image.info:
        # Expand color-key transparency before resampling changes pixel values.
        image = image.convert('RGBA')
    else:
        image = image.convert('RGB')
    image.thumbnail((MAX_EDGE, MAX_EDGE), Image.Resampling.LANCZOS)
    if image.mode == 'RGBA':
        background = Image.new('RGB', image.size, 'white')
        background.paste(image, mask=image.getchannel('A'))
        return background
    return image


def verify_webp(path, expected_size):
    """Decode pixels as Pillow's verify() alone may only check the header."""
    with Image.open(path) as converted:
        if converted.format != 'WEBP' or converted.size != expected_size:
            raise ValueError(f'Expected WebP of size {expected_size}, got {converted.format} {converted.size}')
        converted.load()


def save_webp(image, output_path, source_extension, source_size):
    image.save(output_path, 'WEBP', lossless=True, quality=100, method=4)
    if source_extension not in JPEG_EXTENSIONS or os.path.getsize(output_path) <= source_size:
        return
    for quality in range(95, -1, -5):
        image.save(output_path, 'WEBP', lossless=False, quality=quality, method=4)
        if os.path.getsize(output_path) < source_size:
            return
