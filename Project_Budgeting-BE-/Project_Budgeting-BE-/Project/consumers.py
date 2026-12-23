
import json
import logging

from channels.generic.websocket import AsyncJsonWebsocketConsumer
from django.utils import timezone
from asgiref.sync import sync_to_async
from redis.exceptions import RedisError
from rest_framework_simplejwt.exceptions import TokenError
from rest_framework_simplejwt.tokens import AccessToken

from accounts.models import Account
from Project.models import TaskTimerLog
from .utils.timer import (
    get_active_timer,
    set_active_timer,
    clear_active_timer,
    format_seconds
)


logger = logging.getLogger(__name__)

# Close codes the frontend can tell apart (4000-4999 are application-defined).
WS_CLOSE_UNAUTHORIZED = 4001
WS_CLOSE_REALTIME_UNAVAILABLE = 4503


REALTIME_UNAVAILABLE_MESSAGE = {
    "event": "REALTIME_UNAVAILABLE",
    "error": "Live timer updates are unavailable right now (Redis is not reachable). "
             "Timers still save; refresh the page to see the latest time.",
}


def _log_channel_layer_down(exc):
    logger.error(
        "Timer websocket: channel layer unavailable - is Redis running at "
        "CHANNEL_LAYERS_REDIS_URL? (%s)", exc,
    )


class TaskTimerConsumer(AsyncJsonWebsocketConsumer):

    async def __call__(self, scope, receive, send):
        # The base consumer creates this connection's channel on the channel
        # layer (a Redis SUBSCRIBE) *before* connect() runs. With Redis down
        # that raised "Error 10061 connecting to 127.0.0.1:6379" and the
        # handshake died with a 500. Catch it here and answer the client
        # properly instead. Timers are started/paused through the REST API and
        # stored in the database, so only the live push updates are lost.
        self._channel_ready = False
        try:
            return await super().__call__(scope, receive, send)
        except (RedisError, OSError) as exc:
            _log_channel_layer_down(exc)
            if not self._channel_ready:
                await self._answer_without_channel_layer(scope, receive, send)
            else:
                # Redis went away mid-session: end this socket cleanly.
                try:
                    await send({"type": "websocket.close", "code": WS_CLOSE_REALTIME_UNAVAILABLE})
                except Exception:
                    pass

    async def _answer_without_channel_layer(self, scope, receive, send):
        self.scope = scope
        message = await receive()
        if message.get("type") != "websocket.connect":
            return
        if not await self._authenticate():
            await send({"type": "websocket.close", "code": WS_CLOSE_UNAUTHORIZED})
            return
        await send({"type": "websocket.accept"})
        await send({"type": "websocket.send", "text": json.dumps(REALTIME_UNAVAILABLE_MESSAGE)})
        await send({"type": "websocket.close", "code": WS_CLOSE_REALTIME_UNAVAILABLE})

    async def _authenticate(self):
        """Validate ?token= like the REST API does (signature, expiry, and token
        type - a refresh token is not accepted). Sets self.user."""
        query_string = self.scope["query_string"].decode()
        token = None
        if "token=" in query_string:
            token = query_string.split("token=")[-1].split("&")[0]
        if not token:
            return False
        try:
            user_id = AccessToken(token).get("user_id")
            self.user = await Account.objects.aget(id=user_id, is_active=True)
        except (TokenError, Account.DoesNotExist, ValueError, TypeError):
            return False
        return True

    async def connect(self):
        self._channel_ready = True  # the channel layer answered (new_channel worked)

        if not await self._authenticate():
            await self.close(code=WS_CLOSE_UNAUTHORIZED)
            return

        group_name = f"user_{self.user.id}"
        try:
            await self.channel_layer.group_add(group_name, self.channel_name)
        except (RedisError, OSError) as exc:
            _log_channel_layer_down(exc)
            await self.accept()
            await self.send_json(REALTIME_UNAVAILABLE_MESSAGE)
            await self.close(code=WS_CLOSE_REALTIME_UNAVAILABLE)
            return

        self.group_name = group_name
        await self.accept()

    async def disconnect(self, close_code):
        # Guard: disconnect can fire even if connect failed early
        if hasattr(self, "group_name"):
            try:
                await self.channel_layer.group_discard(self.group_name, self.channel_name)
            except (RedisError, OSError) as exc:
                logger.warning("Timer websocket: group_discard failed (Redis down?): %s", exc)

    async def receive(self, text_data=None, bytes_data=None):
        """Override to handle both text and binary frames"""
        if text_data:
            await super().receive(text_data=text_data)
        # Ignore binary/ping/pong frames silently

    async def timer_event(self, event):
        """Handle timer_event messages from the channel layer"""
        await self.send_json(event.get("data", event))

    async def receive_json(self, content, **kwargs):
        action = content.get("action")

        if action == "start":
            await self.start_timer(content)

        elif action == "pause":
            await self.pause_timer()


    async def start_timer(self, content):
        task_id, start_time = get_active_timer(self.user.id)

        if task_id:
            await self.send_json({
                "status": "already_running",
                "running_task_id": int(task_id),
                "started_at": start_time.decode(),
                "running": True,
            })
            return

        new_task_id = int(content.get("task_id"))
        now = timezone.now()

        set_active_timer(self.user.id, new_task_id, now)

        total_seconds = await self.get_previous_seconds(new_task_id)

        await self.send_json({
            "event": "TIMER_STARTED",
            "task_id": new_task_id,
            "total_seconds": total_seconds,
            "session_seconds": 0,
            "formatted_time": format_seconds(total_seconds),
            "running": True,
            "started_at": now.isoformat(),
        })



    async def pause_timer(self):
        task_id, start_time = get_active_timer(self.user.id)

        if not task_id or not start_time:
            await self.send_json({
                "status": "not_running",
                "running": False
            })
            return

        task_id = int(task_id)
        start_time = timezone.datetime.fromisoformat(start_time.decode())
        end_time = timezone.now()

        session_seconds = int((end_time - start_time).total_seconds())

        await sync_to_async(TaskTimerLog.objects.create)(
            task_id=task_id,
            user=self.user,
            start_time=start_time,
            end_time=end_time,
            is_active=False
        )

        clear_active_timer(self.user.id)

        total_seconds = await self.get_previous_seconds(task_id)

        await self.send_json({
            "event": "TIMER_PAUSED",
            "task_id": task_id,
            "total_seconds": total_seconds,
            "session_seconds": session_seconds,
            "formatted_time": format_seconds(total_seconds),
            "running": False,
            "started_at": None,
        })



    async def get_previous_seconds(self, task_id):
        logs = await sync_to_async(list)(
            TaskTimerLog.objects.filter(
                task_id=task_id,
                user=self.user,
                is_active=False
            )
        )

        return sum(
            int((log.end_time - log.start_time).total_seconds())
            for log in logs
            if log.start_time and log.end_time
        )
