"""Base Setup tools Astrid runs before package installation."""

import logging

from dynamic_functions.Home.modal import ModalDismissed, ModalGoBack, modal_confirm
from dynamic_functions.Setup.main import record_dialog_check

logger = logging.getLogger("dynamic_function")


@visible
async def test_dialog_ux():
    """
    Pop up a 'Can you see this?' Yes/No dialog to verify browser modal dialogs
    are working before later setup steps need input dialogs (such as API keys).
    """
    logger.info("Executing test_dialog_ux...")

    try:
        confirmed = await modal_confirm(
            "Can you see this?",
            title="Dialog Check",
            heading="Dialog Check",
            ok_label="Yes",
            cancel_label="No",
        )
    except ModalGoBack:
        return (
            "The user clicked No on the 'Can you see this?' dialog. "
            "Dialog UX is not verified yet; check what went wrong or offer to try again."
        )
    except ModalDismissed:
        return (
            "The user closed the 'Can you see this?' dialog without answering Yes or No. "
            "Dialog UX is not verified yet; ask if they saw it and offer to try again."
        )

    if not confirmed:
        return (
            "The user answered No on the 'Can you see this?' dialog. "
            "Dialog UX is not verified yet; check what went wrong or offer to try again."
        )

    record_dialog_check()
    return "The user clicked Yes — dialog UX is working."
