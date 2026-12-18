import logging

logger = logging.getLogger("dynamic_function")

# Tools/ holds the tools a bot uses to set Media up on this machine. Loaded
# directly when a bot clocks into $Media/Robot as a subjob (see Chat/subjob.py).


@visible
@index
async def index():
    """Media setup tools"""
    return "Media robot tools"
