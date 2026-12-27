# 6-color pure palette (RGB)
PALETTE_RGB: list[tuple[int, int, int]] = [
    (35, 28, 45),  # Black
    (184, 202, 198),  # White
    (207, 212, 4),  # Yellow
    (150, 28, 23),  # Red
    (12, 84, 172),  # Blue
    (29, 90, 72),  # Green
]

RGB_TO_EPD: dict[tuple[int, int, int], int] = {
    (35, 28, 45): 0x0,  # Black
    (184, 202, 198): 0x1,  # White
    (207, 212, 4): 0x2,  # Yellow
    (150, 28, 23): 0x3,  # Red
    (12, 84, 172): 0x5,  # Blue
    (29, 90, 72): 0x6,  # Green
}
