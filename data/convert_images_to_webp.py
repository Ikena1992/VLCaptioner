from dataset_files import CONVERSION_EXTENSIONS as image_extensions
from webp_conversion import prepare_webp, save_webp, verify_webp
from file_io import atomic_path
from runtime_config import pipeline_images
import os
from image_failures import is_skipped, skip_image
from PIL import Image
from tqdm import tqdm

# Folder named 'images' one level above this script
folder_path = pipeline_images().as_posix()
folder_path = os.path.abspath(folder_path)


def unchanged(before, path):
    after = os.stat(path, follow_symlinks=False)
    return (os.path.samestat(before, after) and before.st_size == after.st_size
            and before.st_mtime_ns == after.st_mtime_ns)


# Get a list of all image files
image_files = [
    f for f in os.listdir(folder_path)
    if f.lower().endswith(image_extensions) and os.path.isfile(os.path.join(folder_path, f))
    and not is_skipped(os.path.join(folder_path, f))
]

failed_files = []
target_counts = {}
for filename in image_files:
    target = (os.path.splitext(filename)[0] + ".webp").casefold()
    target_counts[target] = target_counts.get(target, 0) + 1

# Process images with a progress bar
for filename in tqdm(image_files, desc="Converting images", unit="image"):
    file_path = os.path.join(folder_path, filename)
    source_extension = os.path.splitext(filename)[1].lower()
    new_filename = os.path.splitext(filename)[0] + ".webp"
    new_file_path = os.path.join(folder_path, new_filename)

    try:
        if target_counts[new_filename.casefold()] > 1:
            raise FileExistsError(f"Multiple source images would write {new_filename}; rename them first")
        if os.path.exists(new_file_path):
            raise FileExistsError(f"Output already exists: {new_file_path}; originals were preserved")
        if os.path.islink(file_path):
            raise ValueError("Skipping symbolic link")
        before = os.stat(file_path)
        with Image.open(file_path) as source:
            img = prepare_webp(source)
        with atomic_path(new_file_path, overwrite=False) as temporary:
            save_webp(img, temporary, source_extension, before.st_size)
            verify_webp(temporary, img.size)
            verified = os.stat(temporary)

        if not unchanged(verified, new_file_path):
            raise OSError("Published WebP changed; original preserved")
        if not unchanged(before, file_path):
            raise OSError("Source changed during conversion; both files were preserved")
        os.remove(file_path)
    except (OSError, ValueError, SyntaxError, EOFError, Image.DecompressionBombError) as error:
        # The shared writer removes unfinished temporary files; keep originals
        # for retry if saving, publication, or final verification fails.
        failed_files.append((file_path, str(error)))
        skip_image(file_path, error)
        tqdm.write(f"Skipped {file_path}: {error}")

print(f"Converted {len(image_files) - len(failed_files)} image(s) to WebP.")
if failed_files:
    print(f"Skipped {len(failed_files)} image(s); originals were preserved:")
    for file_path, error in failed_files:
        print(f"  {file_path}: {error}")
print("Done!\n")
