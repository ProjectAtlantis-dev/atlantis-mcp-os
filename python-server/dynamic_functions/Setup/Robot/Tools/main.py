import logging

logger = logging.getLogger("dynamic_function")

# Tools/ holds Setup's housekeeping tools. Package setup runs in each package's
# own Robot folder via start_subjob / finish_subjob (see Chat/subjob.py).


@visible
@index
async def index():
    """Setup package installer tools"""
    return "Setup robot tools"
