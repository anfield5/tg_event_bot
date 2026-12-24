"""What the join form says to the PERSON filling it, in the three supported languages (uk / en / es).
Admin-facing texts (the /joinform commands) stay English."""

LANGS = {"uk": ("🇺🇦", "Українська"), "en": ("🇬🇧", "English"), "es": ("🇪🇸", "Español")}
DEFAULT_LANG = "en"

TEXTS = {
    "en": {
        "bad_link": "This link doesn't work (any more). Ask the admin for a new one.",
        "taken": "This link has been taken by someone else. Ask the admin for your own link.",
        "used": "This link has been used already. Ask the admin for a new one if you need it.",
        "inactive": "This form is not active right now. Please contact the admin.",
        "no_questions": "This form has no questions at the moment. Please contact the admin.",
        "choose_language": "🌐 Choose your language",
        "hello": "👋 Hi! Please answer a few short questions - then I'll send you the invitation.",
        "hello_open": "👋 Hi! Please answer a few short questions.",
        "continue": "Let's continue where you stopped.",
        "question_n": "Question {n} of {total}",
        "type_answer": "(type your answer)",
        "tap_button": "Please tap one of the buttons:",
        "type_please": "Please type your answer.",
        "too_long": "That is too long - please keep it under {limit} characters.",
        "saved_failed": "Thank you, your answers are saved ✅\n\nI couldn't create your invitation right now - I told the admin. "
                        "Open the same link again a bit later and I'll try once more.",
        "saved_invite": "Thank you, your answers are saved ✅\n\nHere is your invitation (one person, valid for {days} days):\n{link}",
        "already_filled": "You have already filled in this form. Thank you! ✅",
        "saved_only": "Thank you, your answers are saved ✅",
    },
    "uk": {
        "bad_link": "Це посилання не працює (або вже не працює). Попросіть в адміністратора нове.",
        "taken": "Це посилання вже використала інша людина. Попросіть в адміністратора власне посилання.",
        "used": "Це посилання вже використано. Якщо потрібно, попросіть в адміністратора нове.",
        "inactive": "Ця форма зараз не активна. Будь ласка, зверніться до адміністратора.",
        "no_questions": "У цій формі поки що немає запитань. Будь ласка, зверніться до адміністратора.",
        "choose_language": "🌐 Оберіть мову",
        "hello": "👋 Привіт! Дай, будь ласка, відповідь на кілька коротких запитань - і я надішлю тобі запрошення.",
        "hello_open": "👋 Привіт! Дай, будь ласка, відповідь на кілька коротких запитань.",
        "continue": "Продовжимо з того місця, де ти зупинився.",
        "question_n": "Запитання {n} з {total}",
        "type_answer": "(напиши свою відповідь)",
        "tap_button": "Будь ласка, натисни одну з кнопок:",
        "type_please": "Будь ласка, напиши свою відповідь.",
        "too_long": "Занадто довго - будь ласка, вклади відповідь у {limit} символів.",
        "saved_failed": "Дякую, твої відповіді збережено ✅\n\nНаразі не вдалося створити запрошення - я повідомив адміністратора. "
                        "Відкрий це саме посилання трохи пізніше, і я спробую ще раз.",
        "saved_invite": "Дякую, твої відповіді збережено ✅\n\nОсь твоє запрошення (для однієї людини, діє {days} дні):\n{link}",
        "already_filled": "Ти вже заповнював(ла) цю форму. Дякую! ✅",
        "saved_only": "Дякую, твої відповіді збережено ✅",
    },
    "es": {
        "bad_link": "Este enlace no funciona (o ya no funciona). Pide uno nuevo al administrador.",
        "taken": "Este enlace ya lo ha tomado otra persona. Pide tu propio enlace al administrador.",
        "used": "Este enlace ya se ha usado. Si lo necesitas, pide uno nuevo al administrador.",
        "inactive": "Este formulario no está activo ahora mismo. Por favor, contacta con el administrador.",
        "no_questions": "Este formulario no tiene preguntas por ahora. Por favor, contacta con el administrador.",
        "choose_language": "🌐 Elige tu idioma",
        "hello": "👋 ¡Hola! Responde, por favor, a unas preguntas cortas y después te mando la invitación.",
        "hello_open": "👋 ¡Hola! Responde, por favor, a unas preguntas cortas.",
        "continue": "Sigamos por donde lo dejaste.",
        "question_n": "Pregunta {n} de {total}",
        "type_answer": "(escribe tu respuesta)",
        "tap_button": "Por favor, pulsa uno de los botones:",
        "type_please": "Por favor, escribe tu respuesta.",
        "too_long": "Es demasiado largo - por favor, usa menos de {limit} caracteres.",
        "saved_failed": "¡Gracias! Tus respuestas están guardadas ✅\n\nAhora mismo no he podido crear tu invitación - se lo he dicho al administrador. "
                        "Abre el mismo enlace un poco más tarde y lo intento de nuevo.",
        "saved_invite": "¡Gracias! Tus respuestas están guardadas ✅\n\nAquí tienes tu invitación (para una persona, válida {days} días):\n{link}",
        "already_filled": "Ya has rellenado este formulario. ¡Gracias! ✅",
        "saved_only": "¡Gracias! Tus respuestas están guardadas ✅",
    },
}


def tr(lang: str, key: str, **values) -> str:
    """A text in `lang` (English if the language or the key is unknown), with {placeholders} filled in."""
    text = TEXTS.get(lang, TEXTS[DEFAULT_LANG]).get(key) or TEXTS[DEFAULT_LANG][key]
    return text.format(**values) if values else text


def guess_lang(user) -> str:
    """The language to use before the person has chosen one: Telegram's own language_code, else English."""
    code = getattr(user, "language_code", None)
    code = code.lower() if isinstance(code, str) else ""
    for lang in LANGS:
        if code == lang or code.startswith(lang + "-"):
            return lang
    return DEFAULT_LANG
