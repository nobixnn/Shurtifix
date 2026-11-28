import logging
from html import escape

from pyrogram.enums import ButtonStyle
from pyrogram.handlers import ChatJoinRequestHandler
from pyrogram.types import InlineKeyboardButton, InlineKeyboardMarkup

import config
from KanhaMusic import anu

LOGGER = logging.getLogger(__name__)


def _join_request_keyboard(bot_username):
    bot_url = f"https://t.me/{bot_username}?start=join_request"
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "🆘 Support",
                    url=config.SUPPORT_CHAT,
                    style=ButtonStyle.DANGER,
                ),
                InlineKeyboardButton(
                    "📢 Updates",
                    url=config.SUPPORT_CHANNEL,
                    style=ButtonStyle.PRIMARY,
                ),
            ],
            [
                InlineKeyboardButton(
                    "🤖 Open Bot",
                    url=bot_url,
                    style=ButtonStyle.SUCCESS,
                )
            ],
        ]
    )


async def send_join_request_dm(client, request):
    """Notify a user privately after they submit a group join request."""
    user = request.from_user
    chat = request.chat

    first_name = escape(user.first_name or "there")
    group_name = escape(chat.title or "the group")
    message = (
        f"✨ <b>Welcome, {first_name}!</b>\n\n"
        f"Your request to join <b>{group_name}</b> has been received. 💫\n\n"
        "Your request is waiting for the group's admins. "
        "You can open the bot using the button below. ❤️"
    )

    try:
        me = await client.get_me()
        keyboard = _join_request_keyboard(me.username)

        try:
            await client.send_photo(
                chat_id=user.id,
                photo=config.START_IMG_URL,
                caption=message,
                reply_markup=keyboard,
            )
        except Exception as photo_error:
            LOGGER.warning(
                "Join-request photo failed for user_id=%s (%s: %s); "
                "sending text fallback",
                user.id,
                type(photo_error).__name__,
                photo_error,
            )
            await client.send_message(
                chat_id=user.id,
                text=message,
                reply_markup=keyboard,
            )

        LOGGER.info(
            "Join-request DM sent to user_id=%s for chat_id=%s",
            user.id,
            chat.id,
        )
    except Exception as exc:
        # Telegram may reject DMs when the user has not started the bot
        # or has blocked it. Never let this interrupt the update handler.
        LOGGER.warning(
            "Could not DM join requester user_id=%s chat_id=%s (%s: %s)",
            user.id,
            chat.id,
            type(exc).__name__,
            exc,
        )


anu.add_handler(
    ChatJoinRequestHandler(send_join_request_dm),
    group=0,
)
