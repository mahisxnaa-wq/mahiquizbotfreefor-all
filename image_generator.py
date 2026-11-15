import io
import textwrap
from PIL import Image, ImageDraw, ImageFont
from typing import List, Optional

def create_question_image(
    question_text: str,
    options: List[str],
    quiz_title: str = "Quiz Challenge",
    brand_name: str = "@MyQuizBot"
) -> io.BytesIO:
    """
    Question and options ke sath ek attractive exam/quiz card image generate karta hai.
    """
    width, height = 1200, 675
    # Elegant dark background (Navy / Slate)
    bg_color = (24, 32, 54)
    card_bg = (35, 45, 75)
    accent_color = (78, 161, 255)  # Telegram Blue accent
    text_color = (255, 255, 255)
    opt_bg = (48, 60, 95)
    opt_text_color = (230, 235, 245)

    img = Image.new("RGB", (width, height), bg_color)
    draw = ImageDraw.Draw(img)

    # Rounded card in the center
    margin = 40
    draw.rounded_rectangle([margin, margin, width - margin, height - margin], radius=24, fill=card_bg)

    # Fonts fallback handling
    try:
        title_font = ImageFont.truetype("arial.ttf", 32)
        q_font = ImageFont.truetype("arial.ttf", 36)
        opt_font = ImageFont.truetype("arial.ttf", 28)
        brand_font = ImageFont.truetype("arial.ttf", 24)
    except Exception:
        # Default font if arial is not found
        title_font = ImageFont.load_default()
        q_font = ImageFont.load_default()
        opt_font = ImageFont.load_default()
        brand_font = ImageFont.load_default()

    # Draw Header (Quiz Title)
    draw.text((margin + 30, margin + 25), quiz_title.upper(), fill=accent_color, font=title_font)
    draw.line([(margin + 30, margin + 70), (width - margin - 30, margin + 70)], fill=(60, 75, 115), width=2)

    # Word wrap Question text
    wrapped_q = textwrap.fill(question_text, width=55)
    draw.text((margin + 30, margin + 95), wrapped_q, fill=text_color, font=q_font)

    # Draw Options (2x2 grid or stacked list)
    y_start = margin + 250
    option_labels = ["A", "B", "C", "D", "E", "F"]

    for i, opt in enumerate(options[:4]):
        col = i % 2
        row = i // 2
        x = margin + 30 + col * 550
        y = y_start + row * 130

        # Option button box
        draw.rounded_rectangle([x, y, x + 520, y + 95], radius=16, fill=opt_bg)
        
        # Circle badge for A, B, C, D
        badge_x, badge_y = x + 15, y + 18
        draw.ellipse([badge_x, badge_y, badge_x + 55, badge_y + 55], fill=accent_color)
        draw.text((badge_x + 18, badge_y + 12), option_labels[i], fill=(255, 255, 255), font=opt_font)

        # Option Text
        wrapped_opt = textwrap.fill(opt, width=28)
        draw.text((badge_x + 75, y + 25), wrapped_opt, fill=opt_text_color, font=opt_font)

    # Branding Footer
    draw.text((width - margin - 220, height - margin - 45), brand_name, fill=(130, 145, 175), font=brand_font)

    # Save to BytesIO
    bio = io.BytesIO()
    bio.name = "quiz_card.jpg"
    img.save(bio, "JPEG", quality=90)
    bio.seek(0)
    return bio


def create_quiz_banner_image(
    title: str,
    total_q: int,
    timer: int,
    creator_name: str = "MAHI 💖",
    quiz_id: str = "QUIZ"
) -> io.BytesIO:
    """
    Quiz Card ke liye ek super attractive HD Poster / Banner create karta hai.
    """
    width, height = 1200, 675
    # Dark luxury indigo / purple gradient style
    bg_color = (20, 24, 45)
    card_bg = (30, 36, 68)
    accent_pink = (255, 105, 180)  # Mahi Pink
    accent_blue = (78, 161, 255)   # Electric Blue
    gold_color = (255, 215, 0)     # Gold
    text_white = (255, 255, 255)
    subtext_color = (190, 205, 235)

    img = Image.new("RGB", (width, height), bg_color)
    draw = ImageDraw.Draw(img)

    # Outer decorative glow border
    margin = 35
    draw.rounded_rectangle(
        [margin - 5, margin - 5, width - margin + 5, height - margin + 5],
        radius=28,
        outline=accent_pink,
        width=3
    )

    # Main Card Body
    draw.rounded_rectangle(
        [margin, margin, width - margin, height - margin],
        radius=25,
        fill=card_bg
    )

    # Fonts
    try:
        header_font = ImageFont.truetype("arial.ttf", 26)
        title_font = ImageFont.truetype("arial.ttf", 46)
        stat_num_font = ImageFont.truetype("arial.ttf", 36)
        stat_label_font = ImageFont.truetype("arial.ttf", 22)
        footer_font = ImageFont.truetype("arial.ttf", 24)
    except Exception:
        header_font = ImageFont.load_default()
        title_font = ImageFont.load_default()
        stat_num_font = ImageFont.load_default()
        stat_label_font = ImageFont.load_default()
        footer_font = ImageFont.load_default()

    # Top Brand Ribbon
    draw.text((margin + 45, margin + 35), "🎀 MAHI QUIZ BOT · LIVE CONTEST 🧸✨", fill=accent_pink, font=header_font)
    draw.line(
        [(margin + 45, margin + 75), (width - margin - 45, margin + 75)],
        fill=(65, 80, 130),
        width=2
    )

    # Quiz Title (cleanly wrapped)
    clean_title = (title or "Quiz Contest").strip()
    wrapped_title = textwrap.fill(clean_title, width=32)
    # Draw title
    draw.text((margin + 45, margin + 110), wrapped_title, fill=text_white, font=title_font)

    # 3 Stat Cards in row
    stats_y = margin + 330
    card_width = 320
    card_height = 130
    spacing = 40
    start_x = margin + 55

    stat_data = [
        ("TOTAL SAWAL", f"{total_q} Questions", accent_blue),
        ("TIMER", f"{timer}s Har Sawal", gold_color),
        ("CREATOR", f"{creator_name[:18]}", accent_pink)
    ]

    for i, (label, val, accent) in enumerate(stat_data):
        x = start_x + i * (card_width + spacing)
        # Stat Box
        draw.rounded_rectangle(
            [x, stats_y, x + card_width, stats_y + card_height],
            radius=18,
            fill=(42, 50, 92),
            outline=accent,
            width=2
        )
        draw.text((x + 25, stats_y + 22), label, fill=subtext_color, font=stat_label_font)
        draw.text((x + 25, stats_y + 60), val, fill=text_white, font=stat_num_font)

    # Bottom Footer Strip
    footer_y = height - margin - 65
    draw.line([(margin + 45, footer_y - 15), (width - margin - 45, footer_y - 15)], fill=(65, 80, 130), width=2)
    draw.text((margin + 50, footer_y), f"🆔 QUIZ ID: {quiz_id}", fill=gold_color, font=footer_font)
    draw.text((width - margin - 350, footer_y), "🎯 100% Free Sabke Liye · Play Now ▶️", fill=subtext_color, font=footer_font)

    # Save output
    bio = io.BytesIO()
    bio.name = f"quiz_{quiz_id}.jpg"
    img.save(bio, "JPEG", quality=92)
    bio.seek(0)
    return bio
