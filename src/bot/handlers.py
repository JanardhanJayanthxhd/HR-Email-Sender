import random
import uuid
from pathlib import Path

from email_validator import EmailNotValidError, validate_email
from telegram import Message, Update
from telegram.ext import ContextTypes

from src.bot.auth import authorized_only
from src.bot.keyboards import (
    approval_keyboard,
    edit_choice_keyboard,
    email_template_keyboard,
    resume_choice_keyboard,
)
from src.config import settings
from src.llm.extractor import extract_job_post
from src.llm.factory import get_llm
from src.logger import log
from src.mailer.email_templates import EMAIL_TEMPLATES, render_email_template
from src.mailer.gmail import send_email
from src.models import JobPost
from src.storage.db import (
    get_applications_by_hr_email,
    get_daily_send_count,
    init_db,
    insert_application,
)


def _list_resumes() -> list[Path]:
    try:
        return list(settings.resume_dir.glob("*.pdf"))
    except OSError:
        log.exception("Failed to scan the resume directory")
        raise


def _get_selected_resume(context: ContextTypes.DEFAULT_TYPE) -> Path | None:
    selected_resume = context.user_data.get("selected_resume")
    if isinstance(selected_resume, Path) and selected_resume.is_file():
        return selected_resume
    if isinstance(selected_resume, str):
        selected_path = Path(selected_resume)
        if selected_path.is_file():
            return selected_path

    resume_files = _list_resumes()
    if len(resume_files) == 1:
        context.user_data["selected_resume"] = resume_files[0]
        return resume_files[0]

    return None


@authorized_only(settings)
async def start_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle /start command."""
    # Check for resumes
    resume_files = _list_resumes()

    if not resume_files:
        await update.message.reply_text(
            "⚠️ No resume found. Please add a PDF to the resume/ directory."
        )
        return

    if len(resume_files) == 1:
        context.user_data["selected_resume"] = resume_files[0]
        await update.message.reply_text(
            f"👋 Welcome! Using resume: {resume_files[0].name}\n\n"
            "Send me a LinkedIn job post to get started."
        )
    else:
        await update.message.reply_text(
            f"👋 Welcome! Found {len(resume_files)} resumes. "
            "You'll choose one when selecting an email template.\n\n"
            "Send me a LinkedIn job post to get started."
        )


@authorized_only(settings)
async def help_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle /help command."""
    help_text = """
🤖 **Job Application Bot**

**How to use:**
1. Paste a LinkedIn job post
2. I'll select one role that best matches your Python/backend/AI experience
3. Choose an email template and, if multiple PDFs are available, a resume
4. Review, edit, send, or skip the email

**Commands:**
/start - Start the bot
/help - Show this help
/resume - Change resume selection

**Tips:**
- Make sure the job post includes an email address
- Check the draft before sending
- Edit if you want to customize the email
"""
    await update.message.reply_text(help_text)


@authorized_only(settings)
async def resume_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle /resume command."""
    resume_files = _list_resumes()
    log.info("Scanned resume directory", resume_count=len(resume_files))

    if not resume_files:
        await update.message.reply_text("⚠️ No resume found.")
        return

    if len(resume_files) == 1:
        context.user_data["selected_resume"] = resume_files[0]
        await update.message.reply_text(f"Using: {resume_files[0].name}")
    else:
        context.user_data["resume_files"] = resume_files
        await update.message.reply_text(
            "Which resume?", reply_markup=resume_choice_keyboard(resume_files)
        )


@authorized_only(settings)
async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle incoming job post text."""
    message = update.effective_message
    if message is None or message.text is None:
        log.warning("Ignored Telegram update without text")
        if message is not None:
            await message.reply_text("Please send the job post as text.")
        return

    job_text = message.text
    log.info("Received job post text", character_count=len(job_text))
    # Check if in edit mode
    waiting_for_edit = context.user_data.get("waiting_for_edit")
    if waiting_for_edit:
        if isinstance(waiting_for_edit, str):
            draft_id = waiting_for_edit
            field = "body"
        else:
            draft_id = waiting_for_edit.get("draft_id")
            field = waiting_for_edit.get("field", "body")

        draft_data = context.user_data.get(draft_id) if draft_id else None
        context.user_data["waiting_for_edit"] = None

        if not draft_data:
            await message.reply_text("❌ Draft expired. Please send the job post again.")
            return

        if field == "subject":
            draft_data["subject"] = job_text.strip()
        else:
            draft_data["body"] = job_text

        await message.reply_text(
            f"📧 **Updated Draft**\n\n**Subject:** {draft_data['subject']}\n\n{draft_data['body']}",
            reply_markup=approval_keyboard(draft_id),
        )
        return

    # Check for multiple job posts
    if len(job_text) > 3000:
        await message.reply_text(
            "⚠️ Found multiple job posts. Please send them one at a time."
        )
        return

    await message.reply_text("🔍 Extracting details...")

    try:
        job_post = await extract_job_post(job_text, get_llm(settings))
        log.info("Extracted job post details")

        if not job_post:
            await message.reply_text(
                "❌ No email address found in the job post. Please check and try again."
            )
            return

        try:
            for hr_email in job_post.hr_emails:
                validate_email(hr_email)
        except EmailNotValidError:
            log.warning("An extracted HR email failed format validation")
            await message.reply_text("❌ Invalid email address format in the job post.")
            return

        previous_applications = {}
        history_error = False
        try:
            await init_db(settings.database_path)
            for hr_email in job_post.hr_emails:
                previous_applications[hr_email] = await get_applications_by_hr_email(
                    settings.database_path, hr_email
                )
        except Exception:
            log.exception("Failed to look up previous applications for extracted HR emails")
            history_error = True

        if history_error:
            history_text = "\n\n⚠️ Could not check previous applications; continuing as usual."
        else:
            history_sections = []
            for hr_email, applications in previous_applications.items():
                if applications:
                    application_lines = "\n".join(
                        f"• {role} at {company} — {timestamp} UTC"
                        for company, role, timestamp in applications
                    )
                    history_sections.append(f"{hr_email}:\n{application_lines}")

            if history_sections:
                history_text = (
                    "\n\nPreviously sent applications to these HR emails:\n"
                    + "\n\n".join(history_sections)
                )
            else:
                history_text = "\n\nNo previous sent applications found for these HR emails."

        context.user_data["pending_application"] = {"job_post": job_post}
        resume_count = len(_list_resumes())
        resume_instruction = (
            " You will then choose a resume to attach."
            if resume_count > 1
            else ""
        )
        await message.reply_text(
            "📋 Extracted job details:\n"
            f"company name: {job_post.company}\n"
            f"hr email(s): {', '.join(job_post.hr_emails)}\n"
            f"role: {job_post.role}\n\n"
            f"{history_text}\n\n"
            f"Choose an email template (1-{len(EMAIL_TEMPLATES)}):"
            f"{resume_instruction}",
            reply_markup=email_template_keyboard(),
        )

    except Exception:
        log.exception("Failed to process job post")
        await message.reply_text(
            "❌ Failed to process the job post.\n\n"
            "Please try rephrasing or check the job post format."
        )


@authorized_only(settings)
async def handle_template_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Render the user's selected email template for the pending application."""
    query = update.callback_query
    if query is None:
        log.warning("Template selection received without a callback query")
        return
    await query.answer()

    message = query.message
    if not isinstance(message, Message):
        log.warning("Template selection received without an accessible message")
        return

    user_data = context.user_data
    if user_data is None:
        await message.reply_text("❌ Session state is unavailable. Please try again.")
        return

    pending = user_data.get("pending_application")
    if not pending:
        await message.reply_text(
            "❌ This template selection expired. Send the job post again."
        )
        return

    if not isinstance(query.data, str):
        await message.reply_text(
            "❌ Invalid template selection. Please send the job post again."
        )
        return

    try:
        template_number = int(query.data.removeprefix("template_"))
        job_post = pending["job_post"]
        if not 1 <= template_number <= len(EMAIL_TEMPLATES):
            raise ValueError("Template number is out of range")
        resume_files = _list_resumes()
        if not resume_files:
            await message.reply_text(
                "❌ No resume found. Please add a PDF to the resume/ directory."
            )
            return
        if len(resume_files) > 1:
            pending["template_number"] = template_number
            pending["resume_files"] = resume_files
            await message.reply_text(
                "Choose a resume to attach to this application:",
                reply_markup=resume_choice_keyboard(
                    resume_files, callback_prefix="application_resume_"
                ),
            )
            return

        resume_path = resume_files[0]
        user_data["selected_resume"] = resume_path
        await _send_email_draft(
            message, context, job_post, template_number, resume_path
        )
    except (ValueError, KeyError):
        log.warning("Invalid or incomplete email template selection")
        await message.reply_text(
            "❌ Invalid template selection. Please send the job post again."
        )


async def _send_email_draft(
    message: Message,
    context: ContextTypes.DEFAULT_TYPE,
    job_post: JobPost,
    template_number: int,
    resume_path: Path,
) -> None:
    user_data = context.user_data
    if user_data is None:
        await message.reply_text("❌ Session state is unavailable. Please try again.")
        return

    draft = render_email_template(
        template_number,
        company=job_post.company,
        role=job_post.role,
    )

    draft_id = str(uuid.uuid4())[:8]
    user_data[draft_id] = {
        "job_post": job_post,
        "subject": draft.subject,
        "body": draft.body,
        "resume_path": resume_path,
    }
    del user_data["pending_application"]

    await message.reply_text(
        f"📋 **Job Details:**\n"
        f"Company: {job_post.company}\n"
        f"Role: {job_post.role}\n"
        f"HR: {', '.join(job_post.hr_emails)}\n"
        f"Resume: {resume_path.name}\n\n"
        f"📧 **Draft Email ({template_number}. "
        f"{EMAIL_TEMPLATES[template_number - 1].name}):**\n\n"
        f"**Subject:** {draft.subject}\n\n"
        f"{draft.body}",
        reply_markup=approval_keyboard(draft_id),
    )


@authorized_only(settings)
async def handle_application_resume_choice(
    update: Update, context: ContextTypes.DEFAULT_TYPE
):
    """Complete an application's draft after a resume was chosen."""
    query = update.callback_query
    if query is None:
        log.warning("Application resume selection received without a callback query")
        return
    await query.answer()

    message = query.message
    if not isinstance(message, Message):
        log.warning("Application resume selection received without an accessible message")
        return

    user_data = context.user_data
    if user_data is None:
        await message.reply_text("❌ Session state is unavailable. Please try again.")
        return

    pending = user_data.get("pending_application")
    if not pending or "template_number" not in pending:
        await message.reply_text(
            "❌ This resume selection expired. Send the job post again."
        )
        return

    if not isinstance(query.data, str):
        await message.reply_text(
            "❌ Invalid resume selection. Please send the job post again."
        )
        return

    try:
        index = int(query.data.removeprefix("application_resume_"))
        resume_files = pending["resume_files"]
        if not 0 <= index < len(resume_files):
            raise ValueError("Resume index is out of range")
        resume_path = resume_files[index]
        if not resume_path.is_file():
            raise ValueError("Selected resume is no longer available")

        template_number = pending["template_number"]
        job_post = pending["job_post"]
    except (ValueError, KeyError, TypeError):
        log.warning("Invalid or incomplete application resume selection")
        await message.reply_text(
            "❌ Invalid resume selection. Please send the job post again."
        )
        return

    user_data["selected_resume"] = resume_path
    await _send_email_draft(
        message, context, job_post, template_number, resume_path
    )


@authorized_only(settings)
async def handle_send_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle Send button callback."""
    await update.callback_query.answer()

    draft_id = update.callback_query.data.replace("send_", "")
    draft_data = context.user_data.get(draft_id)

    if not draft_data:
        await update.callback_query.message.reply_text("❌ Draft expired.")
        return

    # Check daily cap (Review Focus #3)
    try:
        await init_db(settings.database_path)
        sent_count = await get_daily_send_count(settings.database_path)
    except Exception:
        log.exception("Failed to check the daily email send limit")
        await update.callback_query.message.reply_text(
            "❌ Could not check the daily send limit. Please try again."
        )
        return

    if sent_count >= settings.daily_send_cap:
        await update.callback_query.message.reply_text(
            f"⚠️ Daily send limit reached ({sent_count}/{settings.daily_send_cap}). "
            "Try again tomorrow."
        )
        return

    # Use the resume selected for this specific draft.
    resume_path = draft_data.get("resume_path")
    if isinstance(resume_path, str):
        resume_path = Path(resume_path)
    if isinstance(resume_path, Path):
        resume_path = resume_path if resume_path.is_file() else None
    else:
        resume_path = _get_selected_resume(context)
    if resume_path is None:
        await update.callback_query.message.reply_text(
            "❌ Resume not found. Please use /resume to select an available PDF."
        )
        return

    await update.callback_query.message.reply_text("📤 Sending email...")

    # Send email
    job_post = draft_data["job_post"]
    success = await send_email(
        to=job_post.hr_emails,
        subject=draft_data["subject"],
        body=draft_data["body"],
        attachment_path=resume_path,
        sender_email=settings.gmail_address,
        sender_password=settings.gmail_app_password,
        sender_name=settings.sender_name,
        reply_to=settings.reply_to_email,
    )

    if success:
        # Log to database
        try:
            await insert_application(
                db_path=settings.database_path,
                company=job_post.company,
                role=job_post.role,
                hr_email=", ".join(job_post.hr_emails),
                subject=draft_data["subject"],
                body=draft_data["body"],
                status="sent",
            )
        except Exception:
            log.exception("Email was sent, but its application record could not be saved")
            await update.callback_query.message.reply_text(
                "✅ Email sent, but the application record could not be saved."
            )
            del context.user_data[draft_id]
            return

        # Random delay for next send
        delay = random.randint(settings.send_delay_min, settings.send_delay_max)

        await update.callback_query.message.reply_text(
            f"✅ Email sent to {', '.join(job_post.hr_emails)}!\n\n"
            f"Sent today: {sent_count + 1}/{settings.daily_send_cap}\n"
            f"(Waiting {delay}s before next send)"
        )

        # Clean up
        del context.user_data[draft_id]
    else:
        await update.callback_query.message.reply_text(
            "❌ Failed to send email. Check your Gmail credentials and network."
        )


@authorized_only(settings)
async def handle_edit_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle Edit button and edit-field callbacks."""
    query = update.callback_query
    await query.answer()

    data = query.data

    if data.startswith("edit_subject_"):
        draft_id = data.removeprefix("edit_subject_")
        draft_data = context.user_data.get(draft_id)
        if not draft_data:
            await query.message.reply_text("❌ Draft expired.")
            return
        context.user_data["waiting_for_edit"] = {"draft_id": draft_id, "field": "subject"}
        await query.message.reply_text("📝 Send me the new subject:")
        return

    if data.startswith("edit_body_"):
        draft_id = data.removeprefix("edit_body_")
        draft_data = context.user_data.get(draft_id)
        if not draft_data:
            await query.message.reply_text("❌ Draft expired.")
            return
        context.user_data["waiting_for_edit"] = {"draft_id": draft_id, "field": "body"}
        await query.message.reply_text("✏️ Send me the new email body:")
        return

    if data.startswith("edit_back_"):
        draft_id = data.removeprefix("edit_back_")
        draft_data = context.user_data.get(draft_id)
        if not draft_data:
            await query.message.reply_text("❌ Draft expired.")
            return
        job_post = draft_data["job_post"]
        await query.message.reply_text(
            f"📋 **Job Details:**\n"
            f"Company: {job_post.company}\n"
            f"Role: {job_post.role}\n"
            f"HR: {', '.join(job_post.hr_emails)}\n\n"
            f"📧 **Draft Email:**\n\n"
            f"**Subject:** {draft_data['subject']}\n\n"
            f"{draft_data['body']}",
            reply_markup=approval_keyboard(draft_id),
        )
        return

    draft_id = data.removeprefix("edit_")
    draft_data = context.user_data.get(draft_id)
    if not draft_data:
        await query.message.reply_text("❌ Draft expired.")
        return

    context.user_data.pop("waiting_for_edit", None)
    await query.message.reply_text(
        "What would you like to edit?",
        reply_markup=edit_choice_keyboard(draft_id),
    )


@authorized_only(settings)
async def handle_skip_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle Skip button callback."""
    await update.callback_query.answer()

    draft_id = update.callback_query.data.replace("skip_", "")
    draft_data = context.user_data.get(draft_id)

    if draft_data:
        # Log as skipped
        await init_db(settings.database_path)
        job_post = draft_data["job_post"]
        await insert_application(
            db_path=settings.database_path,
            company=job_post.company,
            role=job_post.role,
            hr_email=", ".join(job_post.hr_emails),
            subject=draft_data["subject"],
            body=draft_data["body"],
            status="skipped",
        )

        del context.user_data[draft_id]

    await update.callback_query.message.reply_text("⏭️ Skipped.")


@authorized_only(settings)
async def handle_email_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle email selection from multiple candidates."""
    await update.callback_query.answer()

    index = int(update.callback_query.data.replace("email_", ""))
    emails = context.user_data.get("candidate_emails", [])

    if index < len(emails):
        context.user_data["selected_email"] = emails[index]
        await update.callback_query.message.reply_text(f"✅ Selected: {emails[index]}")


@authorized_only(settings)
async def handle_resume_choice(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Handle resume selection from multiple files."""
    await update.callback_query.answer()

    index = int(update.callback_query.data.removeprefix("resume_"))
    resume_files = context.user_data.get("resume_files", [])

    if 0 <= index < len(resume_files):
        context.user_data["selected_resume"] = resume_files[index]
        await update.callback_query.message.reply_text(
            f"✅ Selected: {resume_files[index].name}\n\nSend me a job post to get started."
        )
