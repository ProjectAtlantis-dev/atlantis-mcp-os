"""Cafe's setup flow: confirm visitor name via Home modal, bind single human slot, start."""

import atlantis

from dynamic_functions.Chat.roster import bind_caller_to_slot, roster_create
from dynamic_functions.Chat.runner import roster_exists, start_owned_stopped_game
from dynamic_functions.Chat.zone import read_zone_app_config
from dynamic_functions.Home.modal import modal_string


async def game_init(game_name: str, game_key: str) -> None:
    caller = atlantis.get_caller()
    if not caller:
        raise RuntimeError("No caller identity in this call context")

    config = read_zone_app_config(game_name)

    # Push configured paths (e.g. $Home for modals) up front before any modal opens.
    for folder_term in config["paths"]:
        await atlantis.client_command(f"/path push {folder_term}")

    if not roster_exists(game_name, game_key):
        # Confirm the visitor's character name up front using Home's string modal
        # (before creating roster.json so dismissing the modal leaves no partial state).
        display_name = await modal_string(
            "Confirm your name for the Atlantis Cafe",
            title="Atlantis Cafe",
            heading="Your Name",
            submit_label="Join",
            initial_value="Chad",
        )
        await roster_create(
            game_name,
            game_key,
            config["scene"],
            bot_sid=config["bot"],
            role=config["role"] or "",
        )
        await bind_caller_to_slot(game_name, game_key, config["ownerSlot"], display_name=display_name)

    await start_owned_stopped_game(game_name, game_key)
