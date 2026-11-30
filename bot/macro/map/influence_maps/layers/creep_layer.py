import numpy as np
from scipy.ndimage import distance_transform_edt, convolve

from bot.macro.map.influence_maps.influence_map import InfluenceMap
from sc2.bot_ai import BotAI
from sc2.position import Point2
from sc2.unit import Unit

class CreepLayer:
    bot: BotAI
    creep_map: InfluenceMap              # boolean mask
    creep_assumed: InfluenceMap          # float32, creep assuming unknown tiles are creep too
    distance_to_creep: InfluenceMap      # float32, grid of distances to nearest creep
    edge: InfluenceMap                   # float32, edge of creep
    density: InfluenceMap                # float32, smoothed creep
    tumor_candidates: InfluenceMap       # erosion 10 radius
    bonus: InfluenceMap                  # float32, bonus danger by creep
    
    # memory maps
    creep_decay: InfluenceMap            # game loop until which tiles around a killed tumor are considered cleared
    last_seen_frame: np.ndarray          # timestamp last visible
    
    grad_x: np.ndarray
    grad_y: np.ndarray
    
    CREEP_BONUS: float = 1.2
    TUMOR_RADIUS: float = 10
    SLOW_UPDATE_INTERVAL: int = 16       # compute heavy maps every N game loops (~0.7s)
    MIN_CREEP_TILES_FOR_SLOW: int = 150  # skip heavy work if creep very small
    FOG_GRACE_FRAMES: int = 120          # after this, tiles become speculative again
    ASSUMPTION_RADIUS: int = 5           # fog creep expansion like before
    CLEAR_RADIUS: int = 6  # tiles around killed tumor to invalidate creep

    def __init__(self, bot: BotAI):
        self.bot = bot
        self.creep_map = InfluenceMap(bot)
        self.creep_assumed = InfluenceMap(bot)
        self.distance_to_creep = InfluenceMap(bot, np.full_like(self.creep_map.map, fill_value=99999, dtype=np.float32))
        self.edge = InfluenceMap(bot)
        self.density = InfluenceMap(bot)
        self.tumor_candidates = InfluenceMap(bot)
        self.bonus = InfluenceMap(bot)
        
        # === Memory tracking ===
        self.creep_decay = InfluenceMap(bot, dtype=np.float32)
        self.last_seen_frame = np.full_like(self.creep_map.map, fill_value=-99999, dtype=np.int32)


        # Gradient of density map (grad_x, grad_y)
        self.grad_x = None
        self.grad_y = None

        # game loop of the last heavy maps computation (None = compute on next update)
        self.last_slow_update_loop: int | None = None
        
    
    def compute_raw_creep(self):
        raw_creep: np.ndarray = self.bot.state.creep.data_numpy.astype(np.float32)
        self.creep_map.map[:] = raw_creep
        
        visible: np.ndarray = self.bot.state.visibility.data_numpy == 2
        
        # update memory
        self.last_seen_frame[visible] = self.bot.state.game_loop
    
    def compute_empty_maps(self):
        self.distance_to_creep.map[:] = np.inf
        self.edge.map[:] = 0.0
        self.density.map[:] = 0.0
        self.tumor_candidates.map[:] = 0.0
        self.bonus.map[:] = 1
        self.grad_x = np.zeros_like(self.density.map)
        self.grad_y = np.zeros_like(self.density.map)
    
    def compute_assumed_creep(self):
        """
        Expand creep in fog ONLY if tile hasn't been seen recently.
        """
        creep: np.ndarray = self.creep_map.map
        visibility: np.ndarray = self.bot.state.visibility.data_numpy
        # 0 = not visible, 1 = fogged, 2 = visible
        unknown: np.ndarray = (visibility == 0)
        fog: np.ndarray = (visibility == 1)
        
        # How long tiles were fogged
        fog_age: np.ndarray = self.bot.state.game_loop - self.last_seen_frame

        # Tiles eligible for speculative creep
        speculative: np.ndarray = unknown | (fog & (fog_age > self.FOG_GRACE_FRAMES))
        
        # decay cleared tile memory
        cleared_active: np.ndarray = self.creep_decay.map > self.bot.state.game_loop
        
        # --- tiles within ASSUMPTION_RADIUS of real creep ---
        # equivalent to convolving with a radius-R disk, but reuses the distance map (needs compute_distance_to_creep first)
        creep_near: np.ndarray = self.distance_to_creep.map <= self.ASSUMPTION_RADIUS

        # --- mark unseen tiles near creep as creep ---
        assumed: np.ndarray = (creep == 1) | (creep_near & speculative)

        # --- clear overrides everything ---
        assumed[cleared_active] = 0
        
        self.creep_assumed.map[:] = assumed.astype(np.float32)
    
    def compute_creep_density(self):
        creep: np.ndarray = self.creep_assumed.map

        # distance to non-creep
        dist_to_noncreep: np.ndarray = distance_transform_edt(creep != 0)

        # Normalize by radius to get values in [0, ~2]
        R = self.TUMOR_RADIUS

        density: np.ndarray = dist_to_noncreep / R   # 0 = border, >=1 inside thick creep
        density = np.clip(density, 0, None).astype(np.float32)

        # recently cleared tiles are already excluded from creep_assumed (see compute_assumed_creep)
        self.density.map[:] = density
    
    def compute_gradients(self):
        self.grad_y, self.grad_x = np.gradient(self.density.map)
    
    def compute_distance_to_creep(self):
        self.distance_to_creep.map[:] = distance_transform_edt(1 - self.creep_map.map)

    def compute_creep_edge(self):
        """Return binary map of tiles on the edge/frontier of creep."""
        # Kernel for neighborhood (3x3)
        kernel: np.ndarray = np.ones((3, 3), dtype=np.float32)
        neighbor_count: np.ndarray = convolve(self.creep_map.map, kernel, mode='constant', cval=0.0)

        # Edge = tile is creep but has at least one neighbor without creep
        edge: np.ndarray = (self.creep_assumed.map == 1) & (neighbor_count < 9)
        self.edge.map[:] = edge.astype(np.float32)
    
    def compute_tumor_candidates(self):
        creep: np.ndarray = self.creep_map.map
        pathing: np.ndarray = self.bot.game_info.pathing_grid.data_numpy
        
        height, width = creep.shape

        ys, xs = np.where(creep)
        ymin = max(0, ys.min())
        ymax = min(height - 1, ys.max())
        xmin = max(0, xs.min())
        xmax = min(width - 1, xs.max())

        # add a margin so tumor detection near edges is correct
        margin = int(self.TUMOR_RADIUS * 1.2) + 2
        cy0 = max(0, ymin - margin)
        cy1 = min(height, ymax + margin + 1)
        cx0 = max(0, xmin - margin)
        cx1 = min(width, xmax + margin + 1)

        # cropped arrays
        creep_sub: np.ndarray = creep[cy0:cy1, cx0:cx1]
        path_sub: np.ndarray = pathing[cy0:cy1, cx0:cx1]

        # -------------------------
        # Fast tumor candidates via EDT (respecting pathing)
        # -------------------------
        # mask of pathable tiles that are NOT creeped (these are blockers)
        noncreep_pathable: np.ndarray = ((creep_sub == 0) & (path_sub == 1)).astype(np.uint8)
        
        # Distance to nearest non-creep tile
        # Tiles that have distance >= R have full creep coverage
        if (noncreep_pathable.any()):
            dist_to_noncreep_pathable: np.ndarray = distance_transform_edt(noncreep_pathable == 0)
        else:
            # no noncreep pathable tiles in crop -> everything creeped or unpathable -> distance large
            dist_to_noncreep_pathable: np.ndarray = np.full_like(creep_sub, fill_value=9999, dtype=np.float32)

        # Build a disk of radius 10
        R = self.TUMOR_RADIUS

        candidate_sub: np.ndarray = ((dist_to_noncreep_pathable >= R) & (path_sub == 1)).astype(np.float32)

        # float32 influence map (1 = candidate, 0 = not)
        # Write candidates into InfluenceMap (only cropped region)
        self.tumor_candidates.map[:] = 0.0
        self.tumor_candidates.map[cy0:cy1, cx0:cx1] = candidate_sub
    
    def compute_bonus(self):
        self.bonus.map[:] = np.where(self.creep_map.map, self.CREEP_BONUS, 1.0).astype(np.float32)

    def compute_decay(self):
        # record visibility timestamps
        visibility = self.bot.state.visibility.data_numpy
        now = self.bot.state.game_loop
        self.last_seen_frame[visibility == 2] = now
    
    def update(self) -> None:
        # cheap maps: every frame
        self.compute_raw_creep()
        if (not self.creep_map.map.any()):
            self.compute_empty_maps()
            # recompute heavy maps as soon as creep appears
            self.last_slow_update_loop = None
            return
        self.compute_decay()
        self.compute_bonus()

        # heavy maps: every SLOW_UPDATE_INTERVAL game loops (creep spreads slowly)
        game_loop: int = self.bot.state.game_loop
        if (
            self.last_slow_update_loop is not None
            and game_loop - self.last_slow_update_loop < self.SLOW_UPDATE_INTERVAL
        ):
            return
        self.last_slow_update_loop = game_loop
        self.compute_distance_to_creep()
        self.compute_assumed_creep()
        self.compute_creep_edge()
        self.compute_creep_density()
        self.compute_gradients()
        self.compute_tumor_candidates()
    
    # -----------------------------
    # Queries
    # -----------------------------
    def closest_creep_edge(self, pos: Point2) -> Point2 | None:
        """Return nearest edge tile (creep frontier) to a position."""
        y_idxs, x_idxs = np.where(self.edge.map)
        if len(x_idxs) == 0:
            return None

        # distances from the tile centers
        dx = x_idxs + 0.5 - pos.x
        dy = y_idxs + 0.5 - pos.y
        dist2 = dx*dx + dy*dy
        idx = np.argmin(dist2)
        return Point2((int(x_idxs[idx]) + 0.5, int(y_idxs[idx]) + 0.5))

    def direction_to_tumor(self, pos: Point2) -> Point2 | None:
        """Return normalized vector pointing toward nearest tumor based on gradient."""
        y, x = int(pos.y), int(pos.x)
        grad_x = self.grad_x[y, x]
        grad_y = self.grad_y[y, x]
        vec = np.array([grad_x, grad_y], dtype=np.float32)
        length = np.linalg.norm(vec)
        if length < 1e-3:
            # Gradient too small → fallback to nearest edge
            target = self.closest_creep_edge(pos)
            if target is None:
                return None
            vec = np.array([target.x - pos.x, target.y - pos.y], dtype=np.float32)
            length = np.linalg.norm(vec)
            if length < 1e-3:
                return None
        return Point2((pos.x + vec[0]/length, pos.y + vec[1]/length))
    
    # ----------------------------------------------------------
    # Nearest creep tile to a given position
    # ----------------------------------------------------------
    def closest_creep_clamp(self, pos: Point2, threshold: float = 0.5) -> Point2 | None:
        density_map = self.density.map
        h, w = density_map.shape

        ys, xs = np.where(self.density.map >= threshold)
        if (len(xs) == 0):
            return None
        
        # Clamp inside map bounds
        cx = max(0, min(pos.x, w - 1))
        cy = max(0, min(pos.y, h - 1))

        # Compute squared distance (from the tile centers) to avoid sqrt cost
        dx = xs + 0.5 - cx
        dy = ys + 0.5 - cy
        dist2 = dx*dx + dy*dy

        idx = np.argmin(dist2)

        # 4) Convert tile → world Point2 (tile center)
        return Point2((int(xs[idx]) + 0.5, int(ys[idx]) + 0.5))
    
    def max_density_in_radius(self, pos: Point2, radius: float) -> tuple[float, Point2 | None]:
        x1, y1, masked = self.density.read_values(pos, radius)
        if (masked.count() == 0):
            return 0.0, None
        
        max_val: float = masked.max()
        if (max_val <= 0):
            return 0.0, None

        # find tile with max density
        ys, xs = np.where(masked == max_val)
        iy = ys[0]
        ix = xs[0]

        # tile center
        return max_val, Point2((int(x1 + ix) + 0.5, int(y1 + iy) + 0.5))
    
    def detect_destroyed_tumor(self, unit: Unit):
        print("editing creep decay with dead tumor")
        # store the expiry game loop (max, not sum: overlapping kills must not extend the clear)
        expiry: int = self.bot.state.game_loop + self.FOG_GRACE_FRAMES
        x1, y1, x2, y2, _, dist = self.creep_decay._region(unit.position, self.CLEAR_RADIUS)
        sub: np.ndarray = self.creep_decay.map[y1:y2, x1:x2]  # view, written in place
        np.maximum(sub, np.where(dist <= self.CLEAR_RADIUS, expiry, 0), out=sub)
        # take the cleared creep into account on the next update
        self.last_slow_update_loop = None