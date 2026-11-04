"""
Shared constants for the whole application.

Keeping the image-extension list here means the GUI filters, the viewer, the
cropper and the converter can never drift apart (they used to hold three
separate copies of the same literal).
"""

# Single source of truth for supported image extensions (lowercase).
IMAGE_EXTENSIONS = ('.jpg', '.jpeg', '.png', '.bmp', '.tiff', '.tif')

# Tk filedialog filter tuple for images, derived from the list above.
IMAGE_FILE_FILTER = (
    "图像文件 (*.jpg *.jpeg *.png *.bmp *.tif *.tiff)",
    "*.jpg *.jpeg *.png *.bmp *.tif *.tiff",
)
