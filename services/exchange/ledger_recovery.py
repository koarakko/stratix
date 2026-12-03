"""Read-only recovery of an in-memory ledger from a dedicated command journal."""

from services.exchange.command_log import CommandJournal, JournalError
from services.exchange.ledger import Ledger, LedgerError, Posting
from services.exchange.ledger_replay_plan import LedgerReplayPlanError, plan_ledger_replay


class LedgerRecoveryError(JournalError):
    """The journal could not be replayed into a complete ledger."""


def recover_ledger(
    journal: CommandJournal, *, protected_accounts, max_commands=100_000
) -> Ledger:
    """Replay one verified snapshot into a fresh ledger, or raise without returning it.

    Use the same protected-account policy used when the journal was recorded.
    Policy is not persisted in the journal. This performs no writes and does
    not synchronize the recovered ledger with a writer that later appends.
    """
    try:
        plan = plan_ledger_replay(journal.entries(), max_commands=max_commands)
    except (LedgerReplayPlanError, JournalError, OSError) as exc:
        raise LedgerRecoveryError("cannot verify and plan ledger snapshot") from exc

    ledger = Ledger(protected_accounts=protected_accounts)
    operations = {
        "post": ledger.post,
        "reserve": ledger.reserve,
        "release": ledger.release,
        "settle": ledger.settle,
        "settle_partial": ledger.settle_partial,
    }
    for entry in plan:
        arguments = dict(entry.arguments)
        try:
            if entry.operation == "post":
                arguments["postings"] = tuple(Posting(*posting) for posting in arguments["postings"])
            # Ledger treats an exact supported retry as a successful no-op.
            operations[entry.operation](**arguments)
        except LedgerError as exc:
            raise LedgerRecoveryError(
                f"ledger rejected sequence {entry.sequence} ({entry.operation})"
            ) from exc
    return ledger
