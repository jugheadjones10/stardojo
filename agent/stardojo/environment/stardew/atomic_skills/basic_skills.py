import re
import time
from stardojo.config import Config
from stardojo.log import Logger
from stardojo.gameio.io_env import IOEnvironment
from stardojo.environment.stardew.skill_registry import register_skill
from env.actions import ActionProxy, _crafting_recipes

PORT = 10783

config = Config()
logger = Logger()
io_env = IOEnvironment()
actionproxy = None
obs_provider = None  # zero-arg callable injected by SkillExecutor; returns processed obs dict
log_sink = None      # callable(message, level, fields) injected by SkillExecutor; persists a note


@register_skill("observe")
def observe():
    """
    Return the current observation dict - the exact same structure shown to you under
    "Current observation (JSON)" in the prompt. Call template: observe()

    Use it inside a program to read live game state and drive loops/conditionals; re-call
    it after actions that change the world. Observe deliberately between actions rather
    than in a tight busy loop.
    """
    return obs_provider()


@register_skill("log")
def log(message, level="info", **fields):
    """
    Record a structured note about the current execution so it is fed back to you on later
    steps. Use it for anomalies, unknown-unknowns, unexpected branches, or any value worth
    remembering. Call template: log(message=..., level=..., <extra keyed fields>)
    For example:
        - call log("could not reach the target stone") to record a plain note
        - call log("blocked by obstacle", level="warn", tile=[3, 4], blocker="Boulder") to record a note with extra fields
        - call log({"event": "harvested", "crop": "parsnip", "count": 3}) to record a structured object

    Parameters:
     - message: The note to record. A string, or any JSON-serializable object such as a dict.
     - level: A short severity or category string such as "info", "warn", or "anomaly".
     - fields: Any additional keyword arguments; each is stored verbatim as a JSON field.
    """
    return log_sink(message, level, fields)


@register_skill("move")
def move(x, y):
    """
    Move to the position (x, y). Call template: move(x = ..., y = ...)
    For example:
        - call move(0, 1) to move to (0, 1)
        - call move(1, 0) to move to (1, 0)

    Parameters:
     - x: The X-coordinate of the destination of move action.
     - y: The Y-coordinate of the destination of move action.

    Returns:
     - A pair (success, reason). success is True if movement succeeded, and reason is None.
       On failure success is False and reason is a short code explaining why. Use it in
       generated programs like: ok, reason = move(x, y); if not ok: ...
       Note: do NOT write "if not move(x, y)" because the return is a (success, reason) pair.

       Possible reason codes:
        - unreachable: the target tile is walkable but no path leads to it (e.g. enclosed).
        - npc_blocked: an NPC stands on the target and there is no free adjacent tile.
        - target_impassable: the target tile itself is blocked (no path onto it).
        - target_impassable:<blocker>: blocked by a specific thing naming the blocker,
          e.g. target_impassable:Stone, target_impassable:Twig, target_impassable:Weeds,
          target_impassable:Tree, target_impassable:LargeStump, target_impassable:LargeLog,
          target_impassable:Boulder.
        - menu_open: a menu/dialog was open so movement did not start. Dismiss it first.
        - warped:<location>: pathing crossed a warp tile (e.g. a door) and you teleported to
          <location> instead of reaching the target. Re-observe; you are no longer on the same
          map, so previous relative coordinates no longer apply.
        - no_response: the game did not respond (timeout / connection issue).
        - unknown: failed for an unclassified reason.

       When reason is target_impassable with a blocker, prefer using the matching tool toward
       the tile instead of retrying move (Stone->Pickaxe, Twig/Tree->Axe, Weeds->Scythe).
    """
    return actionproxy.move(x, y)


# @register_skill("move_step")
# def move_step(direction):
#     """
#     Move to the direciton
#
#     Parameters:
#      - direction: a integer, 0 for stay still, 1 for move up, 2 for move right, 3 for move down, 4 for move left
#     """
#     actionproxy.move_step(direction=direction)

# @register_skill("turn")
# def turn(direction):
#     """
#     Turn to the direction, Call template: turn(direction = ...)

#     Parameters:
#      - direction: a string, up, right, down, and left.
#     """
#     direction_int = 0
#     if direction == "up":
#         direction_int = 0
#     elif direction == "right":
#         direction_int = 1
#     elif direction == "down":
#         direction_int = 2
#     elif direction == "left":
#         direction_int = 3
#     actionproxy.turn(direction_int)


@register_skill("craft")
def craft(item):
    """
    Craft an item based on its name. Call template: craft(item = ...)
    For example:
        - call craft("chest") to craft chest

    Parameters:
     - item: The name of the item to craft. A string

    Returns:
     - A pair (success, reason). (True, None) on success. On failure (False, reason),
       where reason is "no_response" (timeout / mod unresponsive) or "busy:<state>" when
       a blocking game event is in progress (e.g. busy:passing_out, busy:menu:LevelUpMenu,
       busy:fading, busy:using_tool).
    """
    message = f"craft%{item}"
    return actionproxy._parse_action_response(actionproxy._post_message(message))
    
# @register_skill("open_map")
# def open_map():
#     """
#     Open the map. Call template: open_map()
#     """
#     message = f"open_map"
#     actionproxy._post_message(message)

# @register_skill("exit_menu")
# def exit_menu():
#     """
#     Exit the current menu. Call template: exit_menu()
#     """
#     message = f"exit_menu"
#     actionproxy._post_message(message)


@register_skill("use")
def use(direction):
    """
    Use an item you choose
    You must move to the target with the right direction before using the tool
    Do any action by "Use"
    Call template: use(direction = ...)
    For example:
        - call use(up) to use against (0,-1)
        - call use(right) to use against (1,0)
        - call use(down) to use against (0,1) 
        - call use(left) to use against (-1,0)

    Parameters:
     - direction: a string, up, right, down, and left.

    Returns:
     - A pair (success, reason). (True, None) on success. On failure (False, reason),
       where reason is "no_response" (timeout / mod unresponsive) or "busy:<state>" when
       a blocking game event is in progress (e.g. busy:passing_out, busy:menu:LevelUpMenu,
       busy:fading, busy:using_tool). Treat busy:passing_out / busy:menu:* as a hard stop;
       you may re-observe and retry on busy:fading / busy:using_tool.
    """
    direction_int = 0
    if direction == "up":
        direction_int = 0
    elif direction == "right":
        direction_int = 1
    elif direction == "down":
        direction_int = 2
    elif direction == "left":
        direction_int = 3
    return actionproxy.use(direction_int)


@register_skill("choose_item")
def choose_item(slot_index):
    """
    Choose the item in the slot. Call template: choose_item(slot_index = ...)
    For example:
        - call choose_item(0) to choose the item in the first slot

    Parameters:
     - slot_index: The index of the inventory slot (0-35). This is an integer

    Returns:
     - A pair (success, reason). (True, None) on success; (False, reason) on failure,
       where reason is "no_response" or "busy:<state>".
    """
    return actionproxy.choose_item(slot_index)


# @register_skill("interact")
# def interact():
#     """
#     Interact with an object or NPC in a specific direction. Call template: interact()
#     """
#     actionproxy.interact()
    
@register_skill("interact")
def interact(direction):
    """
    Interact with an object or NPC in a specific direction. Also you can call interact to harvest crops. Call template: interact(direction = ...)
    For example:
        - call interact(up) to interact with (0,-1)
        - call interact(right) to interact with (1,0)
        - call interact(down) to interact with (0,1) 
        - call interact(left) to interact with (-1,0)


    Parameters:
     - direction: a string, up, right, down, and left.

    Returns:
     - A pair (success, reason). (True, None) on success. On failure (False, reason),
       where reason is "no_response" (timeout / mod unresponsive) or "busy:<state>" when
       a blocking game event is in progress (e.g. busy:passing_out, busy:menu:LevelUpMenu,
       busy:fading, busy:using_tool). Treat busy:passing_out / busy:menu:* as a hard stop;
       you may re-observe and retry on busy:fading / busy:using_tool.
    """
    direction_int = 0
    if direction == "up":
        direction_int = 0
    elif direction == "right":
        direction_int = 1
    elif direction == "down":
        direction_int = 2
    elif direction == "left":
        direction_int = 3
    return actionproxy.interact(direction_int)




@register_skill("choose_option")
def choose_option(option_index, quantity=None, direction=None):
    """
    Choose an option from a list of options presented by an NPC or object, with optional parameters for buying. Index starts from 1, 0 to close the menu. Call template: choose_option(option_index = ...)
    For example:
        choose_option(0,0) to close the menu
        choose_option(1,0) to choose the first option or continue the chat when there is no option
        choose_option(2,1) to choose the second option with quantity 1
        choose_option(1,1,"in") to choose the first option with quantity 1 and direction in
        choose_option(1,1,"out") to choose the first option with quantity 1 and direction out

    Parameters:
     - option_index: The index of the option to choose. This is an integer. 0 to close the menu, 1 to continue the chat.
     - quantity: An optinal integer, the quantity of items to buy if interacting with a shop menu, default is None.
     - direction: A string, in, out, indicating the direction of the option, default is None. Sell or put to a box or a bin option is out, buy or take from a box or a bin option is in.

    Returns:
     - A pair (success, reason). (True, None) on success; (False, reason) on failure,
       where reason is "no_response" or "busy:<state>".
    """
    direction_int = 0
    if direction == "in":
        direction_int = 0
    elif direction == "out":
        direction_int = 1
    return actionproxy.choose_option(option_index, quantity, direction_int)

# @register_skill("sell_current_item")
# def sell_current_item():
#     """
#     Sell the current item in the inventory to the current shop. Call template: sell_current_item()
#     """
#     actionproxy.sell_current_item()

# @register_skill("take_from_chest")
# def take_from_chest(index, quantity):
#     """
#     Take the item from chest at index to inventory, with the given quantity. Call template: take_from_chest(0, 1)
#     Only call when the chest menu is open.

#     Parameters:
#      - index: The index of the item in the chest. An integer
#      - quantity: The quantity of the item to take. An integer
#     """
#     actionproxy.take_from_chest(index, quantity)

# @register_skill("put_to_chest")
# def put_to_chest(index, quantity):
#     """
#     Put the item from inventory at index to chest, with the given quantity. Call template: put_to_chest(0, 1).
#     Only call when the chest menu is open.
#     Parameters:
#      - index: The index of the item in the inventory. An integer
#      - quantity: The quantity of the item to put. An integer
#     """
#     actionproxy.put_to_chest(index, quantity)



@register_skill("attach_item")
def attach_item(slot_index):
    """
    Attach the item to the slot. Call template: attach_item(slot_index = ...)
    For example:
        - call attach_item(0) to attach the item in the first slot to the current tool

    Parameters:
     - slot_index: The index of the inventory slot (0-35). This is an integer

    Returns:
     - A pair (success, reason). (True, None) on success; (False, reason) on failure,
       where reason is "no_response" or "busy:<state>".
    """
    return actionproxy.attach_item(slot_index=slot_index)



@register_skill("unattach_item")
def unattach_item():
    """
    Unattach the item from the current tool. Call template: unattach_item()

    Returns:
     - A pair (success, reason). (True, None) on success; (False, reason) on failure,
       where reason is "no_response" or "busy:<state>".
    """
    return actionproxy.unattach_item()


@register_skill("confirm_level_up")
def confirm_level_up(profession_choice=None):
    """
    Press "OK" on the end-of-day level-up menu to dismiss it, choosing a profession when the
    game asks. Call template: confirm_level_up() or confirm_level_up(profession_choice=...)

    Only call this when the observation shows current_menu["type"] == "LevelUpMenu" (the game
    levels a skill up at the end of the day and blocks all other actions until the menu is
    dismissed; other primitives return busy:menu:LevelUpMenu while it is up).

    On a profession level (skill level 5 or 10) the menu offers a choice, surfaced exactly like
    a dialogue: read current_menu["responses"], where each entry has a "responsekey" (the
    1-based choice index) and a "responsetext" (the profession's title and effects). Pass the
    chosen index as profession_choice (e.g. confirm_level_up(profession_choice=1) or
    confirm_level_up(profession_choice=2)). On a regular level-up there is no choice, so just
    call confirm_level_up(). If you omit profession_choice on a profession level, the first
    option is picked so the run does not stall.

    Parameters:
     - profession_choice: An optional integer (1-based) selecting a profession on level 5/10,
       matching current_menu["responses"][i]["responsekey"]. Omit on regular level-ups.

    Returns:
     - A pair (success, reason). (True, None) on success. On failure (False, reason), where
       reason is "no_level_up_menu" (no level-up menu is open), "level_up_not_ready" (menu is
       still appearing; re-observe and retry), or "no_response" (timeout / mod unresponsive).
    """
    return actionproxy.confirm_level_up(profession_choice)


@register_skill("menu")
def menu(option, menu_name):
    """
    Open or close a certain menu. Call template: menu(option = ..., menu_name = ...)
    For example:
        - call menu("open", "map") to open the map
        - call menu("close", "current_menu") to close the current menu

    Parameters:
     - option: A string, open or close.
     - menu_name: A string, the name of the menu. The candidates for menu_name: map

    Returns:
     - A pair (success, reason). (True, None) on success; (False, reason) on failure,
       where reason is "no_response" or "busy:<state>". Returns (False, "unknown_menu")
       for an unrecognized open request.
    """
    if option == "close":
        return actionproxy.exit_menu()
    else:
        if menu_name == "map":
            return actionproxy.open_map()
    return False, "unknown_menu"


#@register_skill("navigate")
#def navigate(name):
#     """
#     Navigate to a certain location. Call template: navigate(name = ...)
#     For example:
#         - call navigate("farm") to navigate to farm
#
#     Parameters:
#      - name: The name of the location to navigate to.
#     """
#     actionproxy.navigate(name)




__all__ = [
    "move",
    "observe",
    "log",
    "craft",
    "use",
    "choose_item",
    "interact",
    "choose_option",
    "attach_item",
    "unattach_item",
    "confirm_level_up",
    "menu",
    #"navigate"
]

