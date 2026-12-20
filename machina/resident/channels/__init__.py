"""Pairing-gated resident channel adapters (Email, Slack, Telegram, webhook)."""

from machina.resident.channels import policy, store
from machina.resident.channels.adapters import (
    ChannelDenied,
    ChannelUnavailable,
    LocalSpoolTransport,
    RecordingTransport,
)
from machina.resident.channels.service import (
    create_channel,
    create_pairing,
    execute_outbound,
    handle_inbound,
    request_outbound,
    resolve_outbound_approval,
)

__all__ = [
    "ChannelDenied",
    "ChannelUnavailable",
    "LocalSpoolTransport",
    "RecordingTransport",
    "create_channel",
    "create_pairing",
    "execute_outbound",
    "handle_inbound",
    "policy",
    "request_outbound",
    "resolve_outbound_approval",
    "store",
]
