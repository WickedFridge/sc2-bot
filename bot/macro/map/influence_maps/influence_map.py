import math
from typing import ClassVar, Iterable, Iterator, Optional
import numpy as np
from scipy.ndimage import convolve
from sc2.bot_ai import BotAI
from sc2.position import Point2
from sc2.unit import Unit

# (x1, y1, x2, y2) in map coordinates, python slicing (y1:y2, x1:x2)
Window = tuple[int, int, int, int]


class InfluenceMap:
    bot: BotAI
    map: np.ndarray[np.float32]

    # kernels are shared by every map, keyed by their sorted rings ((radius, weight), ...)
    _kernel_cache: ClassVar[dict[tuple[tuple[float, float], ...], np.ndarray]] = {}

    def __init__(self, bot: BotAI, map: np.ndarray = None, dtype: type = np.float32) -> None:
        self.bot = bot
        if (map is not None):
            self.map = map
        else:
            height, width = self.bot.game_info.pathing_grid.data_numpy.shape
            self.map = np.zeros((height, width), dtype=dtype)

    def __getitem__(self, pos: Point2) -> float:
        new_pos: Point2 = pos.rounded
        height, width = self.shape
        
        if (not (0 <= new_pos.x < width and 0 <= new_pos.y < height)):
            print(f'Error: {pos} is out of range')
            return 0
        
        return self.map[new_pos.y][new_pos.x]

    def __setitem__(self, pos: Point2, value: float) -> None:
        new_pos: Point2 = pos.rounded
        self.map[new_pos.y][new_pos.x] = value

    def __iter__(self) -> Iterator[Point2]:
        return iter(self.map)
    
    @property
    def shape(self):
        return self.map.shape
    
    @property
    def inverted(self):
        return ~self.map
    
    def _region(
        self, pos: Point2, radius: float, exact_dist = True
    ) -> Optional[tuple[int, int, int, int, np.ndarray, np.ndarray]]:
        """
        Returns all geometry needed for reading or writing influence maps.
        use exact_dist = True to get exact distance instead of squared distance

        Output:
            x1, y1, x2, y2 : int
                Bounding box in map coordinates (Python slicing: y1:y2, x1:x2).

            submap : np.ndarray
                View of the map inside the bounding box.

            dx, dy : np.ndarray
                Distance from center in each direction (same shape as submap).

            dist_sq : np.ndarray
                Squared distance to center for each tile.

            dist : np.ndarray (replaces dist_sq)
                Actual distance (uses sqrt) for callers that need true radius.
        """

        # exact float center
        cx: float = pos.x
        cy: float = pos.y

        height, width = self.shape

        # --- clamp center into map ---
        cx: float = float(min(max(cx, 0), width - 1))
        cy: float = float(min(max(cy, 0), height - 1))

        # integer bounding box of the tiles whose center (index + 0.5) can be within radius
        x1: int = max(0, math.floor(cx - radius - 0.5))
        x2: int = min(width,  math.ceil(cx + radius + 1))
        y1: int = max(0, math.floor(cy - radius - 0.5))
        y2: int = min(height, math.ceil(cy + radius + 1))

        # Extract submap view
        submap: np.ndarray = self.map[y1:y2, x1:x2]

        # local grid
        local_h: int = y2 - y1
        local_w: int = x2 - x1
        yy, xx = np.ogrid[0:local_h, 0:local_w]

        # Convert local coordinates to world coordinates of the tile centers
        # (tile i covers [i, i + 1), consistently with Point2.rounded which floors)
        tile_x: np.ndarray = xx + x1 + 0.5
        tile_y: np.ndarray = yy + y1 + 0.5
        
        # Distances
        dx: np.ndarray = tile_x - cx
        dy: np.ndarray = tile_y - cy

        dist_array: np.ndarray = (
            dx * dx + dy * dy
            if exact_dist == False
            else np.sqrt(dx * dx + dy * dy)
        )

        return x1, y1, x2, y2, submap, dist_array
    
    def read_values(
        self, pos: Point2 | Unit, radius: float = 5,
    ) -> tuple[int, int, np.ma.MaskedArray]:
        
        x1, y1, _, _, submap, dist_sq = self._region(pos, radius, exact_dist=False)

        # Squared distance mask (FAST)
        radius_sq: float = radius * radius
        circle_mask: np.ndarray = dist_sq <= radius_sq

        # Valid tiles = inside circle AND not environment (999)
        valid_mask = circle_mask & (submap != 999)

        masked_values = np.ma.masked_array(submap, mask=~valid_mask)

        return x1, y1, masked_values
    
    def update(
        self,
        position: Point2,
        radius: float,
        value: float,
        min_radius: float = 0.0,
        density_alpha: float = 0.3,
    ):
        if (radius <= 0 or value == 0):
            return

        x1, y1, x2, y2, _, dist = self._region(position, radius, exact_dist=True)

        # Uniform density inside radius, excluding inner hole
        in_outer: np.ndarray = dist <= radius
        in_inner: np.ndarray = (dist <= min_radius) if (min_radius > 0) else np.zeros_like(in_outer)
        density: np.ndarray = (in_outer & ~in_inner).astype(float)

        # Center bonus: calculated relative to effective zone (excluding inner hole)
        # so tiles just outside the hole don't get inflated bonuses
        effective_dist: np.ndarray = np.clip(dist - min_radius, 0.0, None)
        effective_radius: float = max(radius - min_radius, 1e-6)
        center_bonus: np.ndarray = 1.0 + density_alpha * np.clip(1.0 - effective_dist / effective_radius, 0.0, 1.0)

        # Combine
        delta: np.ndarray = value * density * center_bonus

        self.map[y1:y2, x1:x2] += delta

    # -----------------------------
    # Painting
    # -----------------------------
    def fill_disk(
        self,
        position: Point2,
        radius: float,
        value: float = 1.0,
        direction: Optional[Point2] = None,
        half_angle: float = math.pi,
    ) -> None:
        """
        Sets (doesn't add) value on the tiles within radius of position.
        With a direction, only fills the sector of ±half_angle (radians) around position -> direction.
        """
        if (radius <= 0):
            return
        x1, y1, x2, y2, submap, dist = self._region(position, radius, exact_dist=True)
        mask: np.ndarray = dist <= radius

        if (direction is not None and half_angle < math.pi):
            vx: float = direction.x - position.x
            vy: float = direction.y - position.y
            length: float = math.hypot(vx, vy)
            if (length > 1e-6):
                yy, xx = np.ogrid[y1:y2, x1:x2]
                # projection of each tile center on the direction, compared to cos(half_angle) * distance
                # (a tile center at distance 0 is always kept)
                projection: np.ndarray = ((xx + 0.5 - position.x) * vx + (yy + 0.5 - position.y) * vy) / length
                mask &= projection >= math.cos(half_angle) * dist

        # submap is a view of self.map: written in place
        submap[mask] = value

    def add_value(self, position: Point2, value: float) -> None:
        """Adds value on the single tile of position (e.g. a unit's worth, before a coverage)"""
        new_pos: Point2 = position.rounded
        height, width = self.shape
        if (0 <= new_pos.x < width and 0 <= new_pos.y < height):
            self.map[new_pos.y, new_pos.x] += value

    # -----------------------------
    # Coverage (convolution)
    # -----------------------------
    @classmethod
    def ring_kernel(cls, rings: Iterable[tuple[float, float]]) -> np.ndarray:
        """
        Kernel giving each tile the weight of the smallest ring containing it, 0 outside the biggest.
        rings: ((radius, weight), ...), e.g. tank splash ((0.4687, 1), (0.7812, 0.5), (1.25, 0.25))
        """
        key: tuple[tuple[float, float], ...] = tuple(sorted((float(radius), float(weight)) for radius, weight in rings))
        kernel: Optional[np.ndarray] = cls._kernel_cache.get(key)
        if (kernel is not None):
            return kernel

        size: int = math.ceil(key[-1][0])
        yy, xx = np.ogrid[-size:size + 1, -size:size + 1]
        dist: np.ndarray = np.sqrt(xx * xx + yy * yy)
        kernel = np.zeros(dist.shape, dtype=np.float32)
        # biggest ring first, so the smaller ones overwrite it
        for radius, weight in reversed(key):
            kernel[dist <= radius] = weight
        cls._kernel_cache[key] = kernel
        return kernel

    @classmethod
    def disk_kernel(cls, radius: float) -> np.ndarray:
        return cls.ring_kernel(((radius, 1.0),))

    def window_around(self, positions: Iterable[Point2], margin: float) -> Optional[Window]:
        """Bounding box of positions, extended by margin and clamped to the map. None if no position."""
        points: list[Point2] = list(positions)
        if (len(points) == 0):
            return None
        height, width = self.shape
        x1: int = max(0, math.floor(min(point.x for point in points) - margin))
        y1: int = max(0, math.floor(min(point.y for point in points) - margin))
        x2: int = min(width, math.ceil(max(point.x for point in points) + margin) + 1)
        y2: int = min(height, math.ceil(max(point.y for point in points) + margin) + 1)
        return x1, y1, x2, y2

    def coverage(self, kernel: np.ndarray | float, window: Optional[Window] = None) -> 'InfluenceMap':
        """
        Each tile gets the kernel-weighted sum of the values around it: how much of this map a tile sees / hits.
        kernel: a radius (uniform disk) or a kernel from ring_kernel / disk_kernel (must be symmetric).
        window: only computed inside it (values outside still count as sources), the rest of the result is 0.
        """
        if (not isinstance(kernel, np.ndarray)):
            kernel = self.disk_kernel(kernel)
        result: InfluenceMap = InfluenceMap(self.bot, np.zeros(self.shape, dtype=np.float32))

        if (window is None):
            result.map[:] = convolve(self.map.astype(np.float32), kernel, mode='constant', cval=0.0)
            return result

        # crop around the window, padded by the kernel size so the sources just outside it are counted
        x1, y1, x2, y2 = window
        pad: int = kernel.shape[0] // 2
        height, width = self.shape
        px1: int = max(0, x1 - pad)
        py1: int = max(0, y1 - pad)
        px2: int = min(width, x2 + pad)
        py2: int = min(height, y2 + pad)
        convolved: np.ndarray = convolve(self.map[py1:py2, px1:px2].astype(np.float32), kernel, mode='constant', cval=0.0)
        result.map[y1:y2, x1:x2] = convolved[y1 - py1:y2 - py1, x1 - px1:x2 - px1]
        return result

    def best_tile(self, window: Optional[Window] = None, valid: Optional[np.ndarray] = None) -> tuple[Optional[Point2], float]:
        """
        Highest-valued tile, inside window if given.
        valid: full-size boolean mask of the allowed tiles. Returns (None, -inf) if no tile is allowed.
        """
        height, width = self.shape
        x1, y1, x2, y2 = window if window is not None else (0, 0, width, height)
        values: np.ndarray = self.map[y1:y2, x1:x2]
        if (valid is not None):
            values = np.where(valid[y1:y2, x1:x2], values, -np.inf)
        if (values.size == 0):
            return None, -math.inf

        iy, ix = np.unravel_index(np.argmax(values), values.shape)
        score: float = float(values[iy, ix])
        if (score == -math.inf):
            return None, score
        # center of the tile, plain floats so the Point2 doesn't carry numpy types
        return Point2((int(x1 + ix) + 0.5, int(y1 + iy) + 0.5)), score

    def reset(self):
        self.map[:] = 0.0