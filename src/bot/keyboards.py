from pathlib import Path

from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from src.mailer.email_templates import EMAIL_TEMPLATES


def approval_keyboard(draft_id: str) -> InlineKeyboardMarkup:
    """Build Send / Edit / Skip keyboard."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("✅ Send", callback_data=f"send_{draft_id}"),
                InlineKeyboardButton("✏️ Edit", callback_data=f"edit_{draft_id}"),
                InlineKeyboardButton("⏭️ Skip", callback_data=f"skip_{draft_id}"),
            ]
        ]
    )


def edit_choice_keyboard(draft_id: str) -> InlineKeyboardMarkup:
    """Build keyboard for choosing which draft field to edit."""
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton("📝 Edit Subject", callback_data=f"edit_subject_{draft_id}"),
                InlineKeyboardButton("✏️ Edit Body", callback_data=f"edit_body_{draft_id}"),
            ],
            [InlineKeyboardButton("⬅️ Back", callback_data=f"edit_back_{draft_id}")],
        ]
    )


def email_choice_keyboard(emails: list[str]) -> InlineKeyboardMarkup:
    """Build numbered email selection keyboard."""
    buttons = [
        [InlineKeyboardButton(f"{i + 1}️⃣ {email}", callback_data=f"email_{i}")]
        for i, email in enumerate(emails)
    ]
    return InlineKeyboardMarkup(buttons)


def resume_choice_keyboard(
    resume_files: list[Path], *, callback_prefix: str = "resume_"
) -> InlineKeyboardMarkup:
    """Build numbered resume selection keyboard."""
    buttons = [
        [
            InlineKeyboardButton(
                f"{i + 1}️⃣ {path.name}", callback_data=f"{callback_prefix}{i}"
            )
        ]
        for i, path in enumerate(resume_files)
    ]
    return InlineKeyboardMarkup(buttons)


def email_template_keyboard() -> InlineKeyboardMarkup:
    """Build a numbered template selection keyboard."""
    buttons = [
        [InlineKeyboardButton(f"{number}. {template.name}", callback_data=f"template_{number}")]
        for number, template in enumerate(EMAIL_TEMPLATES, start=1)
    ]
    return InlineKeyboardMarkup(buttons)
