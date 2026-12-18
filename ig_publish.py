"""Публикация фото, каруселей, роликов и историй в Instagram через Graph API."""
import json
import os
import sys
import time

import requests

API_VERSION = "v21.0"
BASE_URL = f"https://graph.instagram.com/{API_VERSION}"


class IGPublishError(Exception):
    pass


class Account:
    def __init__(self, name, ig_id, token):
        self.name = name
        self.ig_id = ig_id
        self.token = token

    @classmethod
    def from_env(cls, name):
        prefix = f"IG_{name.upper()}"
        ig_id = os.environ.get(f"{prefix}_ID")
        token = os.environ.get(f"{prefix}_TOKEN")
        if not ig_id or not token:
            raise IGPublishError(f"Не заданы {prefix}_ID / {prefix}_TOKEN в переменных окружения")
        return cls(name, ig_id, token)

    def _request(self, method, path, **params):
        params["access_token"] = self.token
        response = requests.request(method, f"{BASE_URL}/{path}", params=params, timeout=60)
        data = response.json()
        if "error" in data:
            raise IGPublishError(data["error"].get("message", str(data["error"])))
        return data

    def _create_container(self, **params):
        return self._request("POST", f"{self.ig_id}/media", **params)["id"]

    def _wait_until_ready(self, creation_id, timeout=300, interval=5):
        elapsed = 0
        while elapsed < timeout:
            status = self._request("GET", creation_id, fields="status_code").get("status_code")
            if status == "FINISHED":
                return
            if status == "ERROR":
                raise IGPublishError(f"Контейнер {creation_id} завершился с ошибкой обработки")
            time.sleep(interval)
            elapsed += interval
        raise IGPublishError(f"Контейнер {creation_id} не обработался за {timeout} секунд")

    def _publish(self, creation_id):
        return self._request("POST", f"{self.ig_id}/media_publish", creation_id=creation_id)["id"]

    def publish_photo(self, image_url, caption=""):
        creation_id = self._create_container(image_url=image_url, caption=caption)
        self._wait_until_ready(creation_id, timeout=60, interval=2)
        return self._publish(creation_id)

    def publish_carousel(self, image_urls, caption=""):
        if not (2 <= len(image_urls) <= 10):
            raise IGPublishError("Карусель должна содержать от 2 до 10 элементов")
        children = [self._create_container(image_url=url, is_carousel_item="true") for url in image_urls]
        creation_id = self._create_container(
            media_type="CAROUSEL", children=",".join(children), caption=caption
        )
        self._wait_until_ready(creation_id, timeout=60, interval=2)
        return self._publish(creation_id)

    def publish_reel(self, video_url, caption="", cover=None, share_to_feed=True,
                      trial=False, graduation_strategy="MANUAL", *, is_ai_generated=False):
        if not isinstance(is_ai_generated, bool):
            raise IGPublishError("is_ai_generated для Reels должен быть true или false")
        params = {
            "media_type": "REELS",
            "video_url": video_url,
            "caption": caption,
            "share_to_feed": "true" if share_to_feed else "false",
        }
        if cover:
            params["cover_url"] = cover
        if trial:
            params["trial_params"] = json.dumps({"graduation_strategy": graduation_strategy})
        if is_ai_generated:
            params["is_ai_generated"] = "true"
        creation_id = self._create_container(**params)
        self._wait_until_ready(creation_id)
        return self._publish(creation_id)

    def publish_story(self, media_url, media_type="photo"):
        params = {"media_type": "STORIES"}
        if media_type == "video":
            params["video_url"] = media_url
        else:
            params["image_url"] = media_url
        creation_id = self._create_container(**params)
        timeout = 300 if media_type == "video" else 60
        self._wait_until_ready(creation_id, timeout=timeout, interval=2)
        return self._publish(creation_id)

    def quota(self):
        data = self._request("GET", f"{self.ig_id}/content_publishing_limit", fields="config,quota_usage")
        items = data.get("data", [])
        return items[0] if items else {}

    def delete_media(self, media_id):
        # Не подтверждено официальной документацией, что DELETE работает в
        # потоке "Instagram API with Instagram Login" (не Facebook Login) —
        # проверяется эмпирически реальным вызовом.
        return self._request("DELETE", media_id)

    def media_fields(self, media_id, fields="like_count,comments_count,media_type,media_product_type,permalink,timestamp"):
        return self._request("GET", media_id, fields=fields)

    def media_insights(self, media_id, metrics):
        return self._request("GET", f"{media_id}/insights", metric=",".join(metrics))

    def account_fields(self, fields="followers_count,media_count,username"):
        return self._request("GET", self.ig_id, fields=fields)

    # --- Комментарии ---

    def list_comments(self, media_id):
        data = self._request(
            "GET", f"{media_id}/comments",
            fields="id,text,username,timestamp,replies{id,text,username}",
        )
        return data.get("data", [])

    def reply_to_comment(self, comment_id, message):
        return self._request("POST", f"{comment_id}/replies", message=message)["id"]

    # --- Личные сообщения ---

    def list_conversations(self, limit=50):
        data = self._request(
            "GET", f"{self.ig_id}/conversations",
            platform="instagram", fields="id,updated_time", limit=limit,
        )
        return data.get("data", [])

    def list_messages(self, conversation_id, limit=25):
        data = self._request(
            "GET", conversation_id,
            fields=f"messages.limit({limit}){{id,created_time,from,to,message}}",
        )
        return data.get("messages", {}).get("data", [])

    def send_message(self, recipient_id, message):
        return self._request(
            "POST", f"{self.ig_id}/messages",
            recipient=json.dumps({"id": recipient_id}),
            message=json.dumps({"text": message}),
        )

    def reply_private(self, comment_id, message):
        """Private Reply — первый текст в личку в ответ на конкретный
        комментарий (`comment_id`). Только текст, кнопок здесь быть не
        может — они появляются лишь в самой переписке, после того как
        получатель сам что-то напишет в ответ (см. send_quick_replies)."""
        return self._request(
            "POST", f"{self.ig_id}/messages",
            recipient=json.dumps({"comment_id": comment_id}),
            message=json.dumps({"text": message}),
        )

    def send_quick_replies(self, recipient_id, text, quick_replies):
        """quick_replies — список {"title": ..., "payload": ...}, максимум
        13 штук, title до 20 символов (иначе Instagram обрежет). Нажатие
        кнопки приходит ТОЛЬКО через вебхук (message.quick_reply.payload) —
        обычный опрос .../messages его не отдаёт, сверено по официальному
        Message Reference 24.08.2026."""
        return self._request(
            "POST", f"{self.ig_id}/messages",
            recipient=json.dumps({"id": recipient_id}),
            message=json.dumps({
                "text": text,
                "quick_replies": [
                    {"content_type": "text", "title": qr["title"], "payload": qr["payload"]}
                    for qr in quick_replies
                ],
            }),
        )


def _main():
    if len(sys.argv) < 3:
        print("Использование: python ig_publish.py <account> quota")
        sys.exit(1)

    account = Account.from_env(sys.argv[1])
    command = sys.argv[2]

    if command == "quota":
        print(account.quota())
    else:
        print(f"Неизвестная команда: {command}")
        sys.exit(1)


if __name__ == "__main__":
    _main()
