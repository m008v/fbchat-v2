"""Public namespace copied into the generated fbchat-v2 package during builds."""

from __future__ import annotations

from ._core import __version__
from ._core._metrics import (
    BotMetrics,
    MetricUpdate,
    MetricsSnapshot,
    prometheus_metrics,
)
from ._core._session import dataGetHome
from ._core._storage import (
    EncryptedFileSessionStorage,
    EnvSessionStorage,
    FileSessionStorage,
    RedisSessionStorage,
    SessionStorageError,
)
from ._core._traffic import SendRateLimit, TransportError
from ._core._transport import AccountTransport
from ._messaging import _changeTheme as changeTheme
from ._messaging import _createNotes as createNotes
from ._messaging import _editMessage as editMessage
from ._messaging._bridge_actions import BridgeActions
from ._messaging._bot import (
    BotAttachment,
    BotContext,
    BotError,
    BotEvent,
    BotManager,
    BotMessage,
    BotRouter,
    EventKind,
    MessengerBot,
)
from ._messaging._listening import listeningEvent
from ._messaging._listening_e2ee import listeningE2EEEvent
from ._messaging._reconnect import ConnectionFailure, ReconnectPolicy
from ._messaging._send import api as SendAPI
from ._messaging._send_e2ee import api as E2EESendAPI

__author__ = "MinhHuyDev"
__license__ = "Apache-2.0"
sendingE2EEEvent = E2EESendAPI

__all__ = [
    "__version__",
    "__author__",
    "__license__",
    "dataGetHome",
    "MessengerBot",
    "BotManager",
    "BotRouter",
    "BotContext",
    "BotEvent",
    "BotAttachment",
    "EventKind",
    "BotMessage",
    "BotError",
    "BotMetrics",
    "MetricUpdate",
    "MetricsSnapshot",
    "prometheus_metrics",
    "EnvSessionStorage",
    "FileSessionStorage",
    "EncryptedFileSessionStorage",
    "RedisSessionStorage",
    "SessionStorageError",
    "AccountTransport",
    "SendRateLimit",
    "TransportError",
    "listeningEvent",
    "listeningE2EEEvent",
    "ReconnectPolicy",
    "ConnectionFailure",
    "BridgeActions",
    "SendAPI",
    "E2EESendAPI",
    "sendingE2EEEvent",
    "editMessage",
    "changeTheme",
    "createNotes",
]
