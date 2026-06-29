# The 7×7 Tile Observation (SMAPI Mod → Agent)

This document explains exactly how StarDojo produces the grid of tiles around the
player ("surroundings") on every observation, from the C# SMAPI mod through the
Python environment to the string the LLM finally sees.

> TL;DR: Python asks the mod for everything within **`size = 3`** tiles of the
> player. The mod scans a square from `player - 3` to `player + 3` on each axis,
> i.e. up to **7×7 = 49 tiles**, and returns one record per tile. Python then
> converts absolute tile coordinates to **player-relative** offsets and flattens
> the whole thing into a human-readable string.

---

## 1. Why "7×7"?

The window radius is the `size` argument. The default request is `size = 3`:

```320:323:env/actions.py
    def observe(self) -> str:
        message = "observe_v2%3"
        ret_str = self._post_message(message)
        return ret_str
```

A radius of 3 means the mod walks every tile from `x - 3` to `x + 3` and
`y - 3` to `y + 3`. That is `(3 + 3 + 1)` = **7** tiles per axis, so **7×7 = 49**
tiles centered on the player — when the player is not near a map edge (see
clamping below).

The same `size = 3` is echoed on the env side when the raw observation is
post-processed:

```249:249:env/stardew_env.py
        obs_json_processed = self.obs_preprocess(obs_json, 3, 3)
```

---

## 2. The request path (Python → mod)

1. **`ActionProxy.observe()`** builds the wire message `"observe_v2%3"`. The
   protocol is `methodName%arg1%arg2...`, so this calls `observe_v2` with a
   single argument `"3"`.

2. The message is sent over a local TCP socket to the mod (`127.0.0.1:<port>`),
   with a 30s timeout for observe calls:

```146:151:env/actions.py
            client_socket.sendall(message.encode('utf-8'))
            is_observe = "observe" in message and "observe_v2" not in message

            if is_observe:
                # print("using mmap to receive message")
                return self.mmap_reader.read_from_mmap()
```

   Note the two transports:
   - **`observe`** (binary CBOR) returns its payload via a shared-memory mmap file.
   - **`observe_v2`** (JSON) returns its payload directly over the socket. This is
     the one `observe()` uses by default.

3. Inside the mod, `ModEntry` parses the message, splits on `%`, looks up the
   method by reflection, and invokes it:

```325:333:StardojoMod/ModEntry.cs
            var parts = message.Split('%');
            // TODO CheckValid
            string methodName = parts[0]; 
            string[]? args = null;
            if (parts.Length > 1)
            {
                args = parts.Skip(1).ToArray();
            }
            var method = typeof(ActionsAPI).GetMethod(methodName);
```

   `observe` / `observe_v2` are also whitelisted so they don't block waiting for
   the player to be idle:

```260:263:StardojoMod/ModEntry.cs
            if (methodName == "resume" || methodName == "pause" || methodName == "observe" || methodName == "get_surroundings" || methodName == "load_game_record" || methodName == "observe_v2")
            {
                return;
            }
```

---

## 3. The mod side (gathering the tiles)

`observe_v2("3", mod)` parses the size and calls into the data exporter:

```252:258:StardojoMod/actions/ActionsAPI.cs
        public static string observe_v2(string sizeS, Mod mod)
        {
            var size = int.Parse(sizeS);
            var data = Actions.ExportGameData_v2(size, mod);
            mod.Monitor.Log("data received");
            return data;
        }
```

`ExportGameData_v2` → `GatherGameData(size, mod)`, which collects all the
observation sections (player, NPCs, game state, farm, menu, screenshot meta…) and
then the surroundings:

```2082:2084:StardojoMod/actions/Actions.cs
            Console.WriteLine("time_point_7: " + DateTime.Now.ToString("HH:mm:ss.fff"));
            var surroundingsData = GetSurroundings(size);
            Console.WriteLine("time_point_8: " + DateTime.Now.ToString("HH:mm:ss.fff"));
```

### 3a. The grid scan and edge clamping

`GetSurroundings(size)` is the heart of the 7×7 logic:

```2833:2848:StardojoMod/actions/Actions.cs
        public static List<TileInfo> GetSurroundings(int size)
        {
            var playPoint = Game1.player.TilePoint;
            int xI = playPoint.X;
            int yI = playPoint.Y;

            var layer = Game1.player.currentLocation.Map.GetLayer("Back");

            int mapWidth = layer.LayerWidth;
            int mapHeight = layer.LayerHeight;
            int minX = Math.Max(0, xI - size);
            int maxX = Math.Min(mapWidth - 1, xI + size);
            int minY = Math.Max(0, yI - size);
            int maxY = Math.Min(mapHeight - 1, yI + size);

            var tileInfoList = new List<TileInfo>();
```

Key points:

- The center is `Game1.player.TilePoint` (the player's current tile).
- `min/max` are clamped to the map bounds with `Math.Max(0, …)` and
  `Math.Min(mapWidth-1, …)`. **Near a map edge you get fewer than 49 tiles** (e.g.
  in a corner you might only get a 4×4 block). The grid is "up to" 7×7, not always.
- It then double-loops `tileX` × `tileY` and builds a `TileInfo` per tile:

```2863:2902:StardojoMod/actions/Actions.cs
            for (int tileX = minX; tileX <= maxX; tileX++)
            {
                for (int tileY = minY; tileY <= maxY; tileY++)
                {
                    TileInfo tileInfo = GetTileInfo(tileX.ToString(), tileY.ToString());

                    // add counter info
                    if (Game1.currentLocation.Name == "SeedShop"){
                        if (tileX == 4 && tileY == 18){
                            tileInfo.furniture_at_tile = "SeedShop Counter";
                        }
                    }
                    ...
                    tileInfoList.Add(tileInfo);
                }
            }
            return tileInfoList;
```

The shop-counter blocks special-case a few known tiles (e.g. the SeedShop counter
at tile `(4, 18)`) and tag them as furniture so the agent can recognize them.

### 3b. What each tile contains

`GetTileInfo(x, y)` inspects the live game state for a single tile and fills a
`TileInfo`:

```2680:2693:StardojoMod/actions/Actions.cs
        public class TileInfo
        {
            public List<int>? position { get; set; }
            public string? object_at_tile { get; set; }
            public string? terrain_at_tile { get; set; }
            public string? building_info { get; set; }
            public string? tile_properties { get; set; }
            public CropInfoInSurroundings? crop_at_tile { get; set; }
            public string? debris_at_tile { get; set; }
            public string? furniture_at_tile { get; set; }
            public string? exit_info { get; set; }
            public string? npc_info { get; set; }
            public bool? placeable { get; set; }
        }
```

Each field is populated by querying a different part of the Stardew location:

| Field | Source in `GetTileInfo` |
|-------|--------------------------|
| `position` | The `[x, y]` **absolute** tile coordinate |
| `object_at_tile` | `currentLocation.objects[key].BaseName` |
| `terrain_at_tile` | `currentLocation.terrainFeatures[key]` type (trees, grass, HoeDirt…) |
| `building_info` | Buildings whose bounding box contains the tile (also `mailbox`) |
| `crop_at_tile` | `HoeDirt.crop` → `seed_id` + `index_harvest` |
| `debris_at_tile` | `currentLocation.debris` chunks whose tile matches |
| `furniture_at_tile` | Furniture bounding boxes / shop counters |
| `exit_info` | `currentLocation.warps` whose target tile matches → scene exit |
| `npc_info` | Characters standing on the tile (+ friendship/talk/gift status) |
| `tile_properties` | "Back" layer tile-index properties (e.g. `Diggable`) |
| `placeable` | `currentLocation.isTilePlaceable(key)` |

The whole `GatherGameData` result is serialized as JSON (`ExportGameData_v2`) and
sent back over the socket.

---

## 4. The env side (decoding + reshaping)

Back in Python, `StarDojo._get_obs()` decodes the JSON, then `obs_preprocess`
processes `SurroundingsData`. Each tile is cleaned: crop seed ids are mapped to
names, debris ids to names, and **empty fields are dropped**:

```301:315:env/stardew_env.py
        surroundings = obs["SurroundingsData"]
        info_list = []
        for info in surroundings:
            if info.get("crop_at_tile") is not None and info["crop_at_tile"] != "" and info["crop_at_tile"].get("seed_id") in _object_id_map:
                info["crop_at_tile"]["seed_name"] = _object_id_map[info["crop_at_tile"]["seed_id"]]["Name"]
                del info["crop_at_tile"]["seed_id"]

            if info.get("debris_at_tile") is not None and info["debris_at_tile"] != "" and info["debris_at_tile"].strip('(O)') in _object_id_map:
                info["debris_at_tile"] = _object_id_map[info["debris_at_tile"].strip('(O)')]["Name"]

            new_info = {}
            for key in list(info.keys()):
                if info[key] != '' and info[key] != []:
                    new_info[key] = info[key]
```

All keys are then lowercased, so `SurroundingsData` becomes `surroundingsdata` in
the dict consumed downstream.

### 4a. Absolute → player-relative coordinates

`StarDojoLLM._tile_info_preprocess` is where the grid becomes **player-centric**.
Each tile's absolute `[x, y]` is converted to an offset from the player:

```153:162:env/llm_env.py
    def _tile_info_preprocess(self, obs : dict):
        surroundings = obs['surroundingsdata']
        center_postion = obs['player']['position']  # [x_c, y_c]
        new_surroundings = []
        for tile in surroundings:
            new_tile = {}
            abs_position = tile['position'] #[x, y]

            rel_position = [abs_position[0] - center_postion[0], abs_position[1] - center_postion[1]]
            new_tile['position'] = rel_position
```

So the player sits at `[0, 0]`, and tiles range roughly from `[-3, -3]` to
`[3, 3]`. Each tile's non-empty contents (building, crop, debris, object, terrain,
furniture, exits, npc) are collapsed into a single `object` list, with the class
path trimmed to its last segment via `get_last_part`:

```163:197:env/llm_env.py
            objects = []
            if tile['building_info'] != '':
                objects.append(self.get_last_part(tile['building_info']))

            if tile['crop_at_tile'] != None:
                ...
            if tile['debris_at_tile'] != '':
                objects.append(self.get_last_part(tile['debris_at_tile']))

            if tile['object_at_tile'] != '':
                objects.append(self.get_last_part(tile['object_at_tile']))

            if tile['terrain_at_tile'] != '':
                objects.append(self.get_last_part(tile['terrain_at_tile']))

            if tile['furniture_at_tile'] != '':
                objects.append(self.get_last_part(tile['furniture_at_tile']))

            if len(objects) != 0:
                new_tile['object'] = objects # else, no object list!

            if tile['exit_info'] != '':
                new_tile['exit to other scene (go to this tile and you will move to other scene)'] = tile['exit_info']

            if tile['npc_info'] != '':
                new_tile['npc on this tile'] = tile['npc_info']

            if tile['tile_properties'] != '':
                new_tile['tile_properties'] = tile['tile_properties']
```

### 4b. Flattening into the final string

`__tile_postprocess` turns the list of relative tiles into one newline-delimited
string, keyed by `[dx, dy]` (optionally annotated with tile properties):

```128:151:env/llm_env.py
    def __tile_postprocess(self, tiles):

        new_tiles = {}

        for tile in tiles:

            if 'tile_properties' in tile.keys():
                new_tiles[f"{tile['position']}({tile['tile_properties']})"] = self.__generate_tile_info(tile)
            else:
                new_tiles[f"{tile['position']}"] = self.__generate_tile_info(tile)

        string = ""

        for tile in new_tiles.keys():
            string += f"{tile}: "
            infos = []
            for info in new_tiles[tile]:
                   infos.append(str(info))

            string += ", ".join(infos) #

            string += "\n"

        return string
```

The result is stored under `obs['surroundings']`, and the raw
`surroundingsdata` is removed:

```199:200:env/llm_env.py
        obs['surroundings'] = self.__tile_postprocess(new_surroundings) # update
        obs.pop('surroundingsdata')
```

A line of the final string looks roughly like:

```
[0, -1]: Tree
[1, 0]: HoeDirt, Parsnip
[-2, 3](Diggable: True): 
```

where the bracketed coordinate is the **offset from the player**.

---

## 5. End-to-end summary

```mermaid
flowchart TD
    A["ActionProxy.observe()<br/>message: observe_v2%3"] --> B[TCP socket 127.0.0.1:port]
    B --> C["ModEntry parses methodName=observe_v2, arg=3"]
    C --> D["ActionsAPI.observe_v2 -> ExportGameData_v2(3)"]
    D --> E["GetSurroundings(3)"]
    E --> F{"loop minX..maxX,<br/>minY..maxY<br/>(clamped to map)"}
    F --> G["GetTileInfo(x,y) per tile<br/>-> TileInfo (object/terrain/crop/...)"]
    G --> H["JSON back over socket"]
    H --> I["StarDojo.obs_preprocess<br/>(clean + lowercase keys)"]
    I --> J["_tile_info_preprocess<br/>abs -> relative [dx,dy]"]
    J --> K["__tile_postprocess<br/>flatten to string"]
    K --> L["obs['surroundings'] -> LLM prompt"]
```

| Stage | File | What it does |
|-------|------|--------------|
| Request | `env/actions.py` | Sends `observe_v2%3` |
| Dispatch | `StardojoMod/ModEntry.cs` | Parses + routes the message |
| API | `StardojoMod/actions/ActionsAPI.cs` | `observe_v2` → `ExportGameData_v2` |
| Grid scan | `StardojoMod/actions/Actions.cs` | `GetSurroundings(size)` builds up to 7×7 tiles |
| Per-tile | `StardojoMod/actions/Actions.cs` | `GetTileInfo` reads live game state |
| Clean | `env/stardew_env.py` | Maps ids→names, drops empties, lowercases |
| Recenter | `env/llm_env.py` | Absolute → player-relative offsets |
| Flatten | `env/llm_env.py` | Builds the final `surroundings` string |

---

## 6. Practical notes

- **Changing the window size**: edit the `"observe_v2%3"` literal in
  `ActionProxy.observe()` (and the matching `obs_preprocess(obs_json, 3, 3)` in
  `stardew_env.py`). A radius `r` yields up to `(2r+1)²` tiles.
- **Edges shrink the grid**: corner/edge positions return fewer tiles because of
  the `Math.Max/Math.Min` clamping — the agent should not assume a fixed 49 tiles.
- **Center tile is included**: `[0, 0]` is the player's own tile, so the grid is
  symmetric around the player when unclamped.
- **Two observe transports exist**: `observe` (CBOR via mmap) and `observe_v2`
  (JSON via socket). The live agent path uses `observe_v2`.
