"""Reject unverified activity protocols before any upstream request."""

from .protocol_status import require_verified_protocol
from .pacing import paced


@paced('冲榜乐消消', kind='task')
def run_rank_lexiaoxiao(client, dry_run=False, emit_prize=None):
    require_verified_protocol("rank_lexiaoxiao")
