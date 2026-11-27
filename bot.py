
import os
import re
import json
import html
import logging
from pathlib import Path
from datetime import datetime, timezone, timedelta

import requests
import feedparser

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)

BOT_TOKEN = os.environ["BOT_TOKEN"]
CHANNEL_ID = os.environ["CHANNEL_ID"]

STATE_FILE = Path(".foot24_state.json")
MAX_POSTS = 2

FEEDS = [
    ("BBC Sport", "https://feeds.bbci.co.uk/sport/football/rss.xml"),
    ("Sky Sports", "https://www.skysports.com/rss/11095"),
]

def load_state():
    try:
        return json.loads(
            STATE_FILE.read_text(encoding="utf-8")
        )
    except (FileNotFoundError, json.JSONDecodeError):
        return {"sent": []}


def clean(value):
    value = re.sub(r"<[^>]+>", " ", value or "")
    return re.sub(
        r"\s+", " ", html.unescape(value)
    ).strip()


def translate_to_french(text):
    """Traduit l'anglais en français avec deux services."""

    if not text:
        return ""

    words = text.split()
    chunks = []
    current = ""

    for word in words:
        test = (current + " " + word).strip()

        if len(test.encode("utf-8")) > 430 and current:
            chunks.append(current)
            current = word
        else:
            current = test

    if current:
        chunks.append(current)

    translations = []

    for chunk in chunks:
        translated = None

        # SERVICE 1 : MyMemory
        try:
            response = requests.get(
                "https://api.mymemory.translated.net/get",
                params={
                    "q": chunk,
                    "langpair": "en|fr"
                },
                timeout=20
            )

            response.raise_for_status()
            data = response.json()

            if str(data.get("responseStatus")) == "200":
                translated = data["responseData"][
                    "translatedText"
                ]

        except Exception as error:
            logging.warning(
                "MyMemory indisponible : %s", error
            )

        # SERVICE 2 : Google Translate
        if not translated:
            try:
                response = requests.get(
                    "https://translate.googleapis.com/translate_a/single",
                    params={
                        "client": "gtx",
                        "sl": "en",
                        "tl": "fr",
                        "dt": "t",
                        "q": chunk
                    },
                    timeout=20
                )

                response.raise_for_status()
                data = response.json()

                translated = "".join(
                    part[0]
                    for part in data[0]
                    if part and part[0]
                )

            except Exception as error:
                logging.warning(
                    "Google Translate indisponible : %s",
                    error
                )

        if translated:
            translations.append(
                html.unescape(translated)
            )
        else:
            logging.error(
                "Échec des deux traductions."
            )
            translations.append(chunk)

    return " ".join(translations)


def get_media(entry):
    image = None
    video = None

    for item in entry.get("media_content", []):
        media_type = item.get("type", "")
        url = item.get("url")

        if url and media_type.startswith("image/"):
            image = image or url

        if url and media_type.startswith("video/"):
            video = video or url

    for item in entry.get("enclosures", []):
        media_type = item.get("type", "")
        url = item.get("href") or item.get("url")

        if url and media_type.startswith("image/"):
            image = image or url

        if url and media_type.startswith("video/"):
            video = video or url

    if not image:
        raw = entry.get("summary", "")

        match = re.search(
            r'<img[^>]+src=["\']([^"\']+)',
            raw,
            re.I
        )

        if match:
            image = match.group(1)

    return image, video


def telegram_send(method, data):
    url = (
        f"https://api.telegram.org/bot"
        f"{BOT_TOKEN}/{method}"
    )

    response = requests.post(
        url,
        data=data,
        timeout=40
    )

    if not response.ok:
        logging.error(
            "Erreur Telegram : %s",
            response.text
        )
        response.raise_for_status()

    return response.json()


def publish(entry, source):
    title_en = clean(
        entry.get("title", "Football News")
    )[:180]

    summary_en = clean(
        entry.get("summary", "")
    )[:350]

    link = entry.get("link", "")

    logging.info(
        "Traduction de : %s", title_en
    )

    title_fr = translate_to_french(title_en)
    summary_fr = translate_to_french(summary_en)

    message = (
        "⚽ <b>FOOT24 | ACTUALITÉ FOOTBALL</b>\n\n"

        "🇫🇷 <b>FRANÇAIS</b>\n"
        f"<b>{html.escape(title_fr)}</b>\n\n"
        f"{html.escape(summary_fr)}\n\n"

        "🇬🇧 <b>ENGLISH</b>\n"
        f"<b>{html.escape(title_en)}</b>\n\n"
        f"{html.escape(summary_en)}\n\n"

        f"📰 Source : {html.escape(source)}\n"
    )

    if link.startswith(("https://", "http://")):
        safe_link = html.escape(
            link, quote=True
        )

        message += (
            f'<a href="{safe_link}">'
            "Lire l'article / Read the article"
            "</a>"
        )

    image, video = get_media(entry)

    # Telegram accepte au maximum 1024 caractères
    # dans une légende de photo ou vidéo.
    if video:
        telegram_send("sendVideo", {
            "chat_id": CHANNEL_ID,
            "video": video,
            "caption": message[:1000],
            "parse_mode": "HTML"
        })

    elif image:
        telegram_send("sendPhoto", {
            "chat_id": CHANNEL_ID,
            "photo": image,
            "caption": message[:1000],
            "parse_mode": "HTML"
        })

    else:
        telegram_send("sendMessage", {
            "chat_id": CHANNEL_ID,
            "text": message[:4000],
            "parse_mode": "HTML",
            "disable_web_page_preview": False
        })

    logging.info(
        "Publication envoyée : %s", title_en
    )


def main():
    state = load_state()
    sent = set(state.get("sent", []))
    articles = []

    cutoff = (
        datetime.now(timezone.utc)
        - timedelta(hours=48)
    )

    for source, url in FEEDS:
        try:
            feed = feedparser.parse(url)

            for entry in feed.entries:
                identifier = (
                    entry.get("id")
                    or entry.get("link")
                )

                if not identifier or identifier in sent:
                    continue

                date = entry.get("published_parsed")

                if date:
                    published = datetime(
                        *date[:6],
                        tzinfo=timezone.utc
                    )

                    if published < cutoff:
                        continue

                articles.append(
                    (identifier, entry, source)
                )

        except Exception:
            logging.exception(
                "Erreur de lecture : %s", source
            )

    articles.sort(
        key=lambda item: (
            item[1].get("published_parsed")
            or ()
        ),
        reverse=True
    )

    if not articles:
        logging.info("Aucun nouvel article.")
        return

    for identifier, entry, source in articles[:MAX_POSTS]:
        try:
            publish(entry, source)
            sent.add(identifier)

        except Exception:
            logging.exception(
                "Échec de publication."
            )
            break

    state["sent"] = list(sent)[-500:]

    STATE_FILE.write_text(
        json.dumps(state),
        encoding="utf-8"
    )


if __name__ == "__main__":
    main()
