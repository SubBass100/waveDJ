"""Pure rotation logic: which item plays next (music vs announcement).

No I/O here, so this is fully unit-testable.

Queue positions refer to *playlist indices* so the UI can highlight the exact
row even when a track appears twice in a playlist.
"""
from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any


@dataclass
class Item:
    source: str  # "music" | "announcement"
    track_id: int
    index: int  # index in the playlist


@dataclass
class AnnRule:
    enabled: bool = True
    every_n: int = 4
    in_a_row: int = 1


class Queue:
    def __init__(self, ids: list[int] | None = None, shuffle: bool = False, repeat: bool = True,
                 rng: random.Random | None = None):
        self.rng = rng or random.Random()
        self.ids: list[int] = list(ids or [])
        self.shuffle = shuffle
        self.repeat = repeat
        self.order: list[int] = self._new_order()
        self.pos = -1  # index into order of the current (last started) item
        self._next_cycle: list[int] | None = None

    # --- helpers -------------------------------------------------------
    def _new_order(self, avoid_first: int | None = None) -> list[int]:
        order = list(range(len(self.ids)))
        if self.shuffle:
            self.rng.shuffle(order)
            # Avoid playing the same track twice in a row across a cycle boundary.
            if avoid_first is not None and len(order) > 1 and order[0] == avoid_first:
                j = self.rng.randrange(1, len(order))
                order[0], order[j] = order[j], order[0]
        return order

    def __len__(self) -> int:
        return len(self.ids)

    def has_tracks(self) -> bool:
        return bool(self.ids)

    def current_index(self) -> int | None:
        if 0 <= self.pos < len(self.order):
            return self.order[self.pos]
        return None

    def current_id(self) -> int | None:
        i = self.current_index()
        return self.ids[i] if i is not None else None

    # --- navigation -----------------------------------------------------
    def peek(self) -> int | None:
        if not self.ids:
            return None
        if self.pos + 1 < len(self.order):
            return self.order[self.pos + 1]
        if not self.repeat:
            return None
        if self._next_cycle is None or len(self._next_cycle) != len(self.ids):
            self._next_cycle = self._new_order(avoid_first=self.current_index())
        return self._next_cycle[0]

    def advance(self) -> int | None:
        """Move to the next item and return its playlist index (None = end)."""
        if not self.ids:
            return None
        if self.pos + 1 < len(self.order):
            self.pos += 1
            return self.order[self.pos]
        if not self.repeat:
            self.pos = len(self.order)  # past the end
            return None
        self.peek()  # make sure _next_cycle exists
        self.order = self._next_cycle or self._new_order()
        self._next_cycle = None
        self.pos = 0
        return self.order[0]

    def back(self) -> int | None:
        if not self.ids:
            return None
        if self.pos > 0:
            self.pos = min(self.pos, len(self.order)) - 1
        elif self.repeat:
            self.pos = len(self.order) - 1
        else:
            self.pos = 0
        return self.order[self.pos]

    def skip(self, n: int = 1) -> None:
        """Move the 'next up' pointer without playing (used by announcements)."""
        if not self.ids:
            return
        for _ in range(abs(n)):
            if n > 0:
                self.advance()
            else:
                if self.pos >= 0:
                    self.pos -= 1
                elif self.repeat:
                    self.pos = len(self.order) - 2

    def jump(self, index: int) -> int | None:
        """Make playlist index the current item; returns it."""
        if not 0 <= index < len(self.ids):
            return None
        if self.shuffle:
            # Bring the chosen index to the slot after the current position.
            if index in self.order:
                self.order.remove(index)
            insert_at = max(0, min(self.pos + 1, len(self.order)))
            self.order.insert(insert_at, index)
            self.pos = insert_at
        else:
            self.order = list(range(len(self.ids)))
            self.pos = index
        self._next_cycle = None
        return index

    def reset(self) -> None:
        self.order = self._new_order()
        self.pos = -1
        self._next_cycle = None

    def set_options(self, shuffle: bool, repeat: bool) -> None:
        self.repeat = repeat
        if shuffle != self.shuffle:
            cur = self.current_index()
            self.shuffle = shuffle
            if shuffle:
                rest = [i for i in range(len(self.ids)) if i != cur]
                self.rng.shuffle(rest)
                self.order = ([cur] if cur is not None else []) + rest
                self.pos = 0 if cur is not None else -1
            else:
                self.order = list(range(len(self.ids)))
                self.pos = cur if cur is not None else -1
            self._next_cycle = None

    def set_tracks(self, new_ids: list[int]) -> None:
        """Replace the track list (playlist edited / folder changed) keeping
        the current track and, in shuffle mode, the already-played history."""
        new_ids = list(new_ids)
        if new_ids == self.ids:
            return
        old_ids, old_order, old_pos = self.ids, self.order, self.pos
        cur_idx = self.current_index()
        cur_id = old_ids[cur_idx] if cur_idx is not None else None
        self.ids = new_ids
        self._next_cycle = None
        n = len(new_ids)
        if n == 0:
            self.order, self.pos = [], -1
            return

        def find(track_id: int, near: int, used: set[int]) -> int | None:
            cands = [i for i, t in enumerate(new_ids) if t == track_id and i not in used]
            return min(cands, key=lambda i: abs(i - near)) if cands else None

        if not self.shuffle:
            self.order = list(range(n))
            if cur_id is None:
                self.pos = -1 if old_pos < 0 else min(old_pos, n) - 1
                return
            idx = find(cur_id, cur_idx, set())
            if idx is not None:
                self.pos = idx
            else:
                # Current track removed: next item should be what now sits at its old slot.
                self.pos = min(cur_idx, n) - 1
            return

        # Shuffle: keep the played part (up to and including current) in order.
        played: list[int] = []
        used: set[int] = set()
        for k in range(0, min(old_pos + 1, len(old_order))):
            oi = old_order[k]
            idx = find(old_ids[oi], oi, used)
            if idx is not None:
                played.append(idx)
                used.add(idx)
        rest = [i for i in range(n) if i not in used]
        self.rng.shuffle(rest)
        self.order = played + rest
        cur_new = find(cur_id, cur_idx, set()) if cur_id is not None else None
        if cur_new is not None and cur_new in played:
            self.pos = played.index(cur_new)
        else:
            self.pos = len(played) - 1

    # --- persistence -----------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        return {"ids": self.ids, "order": self.order, "pos": self.pos}

    def restore(self, d: dict[str, Any]) -> None:
        """Restore position from a saved dict, adapting to the current ids."""
        try:
            saved_ids = list(d.get("ids", []))
            order = list(d.get("order", []))
            pos = int(d.get("pos", -1))
        except (TypeError, ValueError):
            return
        if saved_ids == self.ids and sorted(order) == list(range(len(self.ids))):
            self.order, self.pos = order, max(-1, min(pos, len(order)))
            return
        # Ids changed while we were down: load the old state then remap.
        if sorted(order) != list(range(len(saved_ids))):
            return
        current = self.ids
        self.ids, self.order, self.pos = saved_ids, order, max(-1, min(pos, len(order)))
        self.set_tracks(current)


class Rotation:
    """Decides the next item given a music queue, an announcement queue and a rule."""

    def __init__(self, rng: random.Random | None = None):
        self.rng = rng or random.Random()
        self.music = Queue(rng=self.rng)
        self.ann = Queue(rng=self.rng)
        self.rule = AnnRule()
        self.songs_since_ann = 0
        self.ann_in_block = 0
        self.current: Item | None = None

    def load_music(self, ids: list[int], shuffle: bool, repeat: bool) -> None:
        self.music = Queue(ids, shuffle, repeat, rng=self.rng)

    def load_ann(self, ids: list[int], shuffle: bool, repeat: bool, rule: AnnRule | None) -> None:
        self.ann = Queue(ids, shuffle, repeat, rng=self.rng)
        self.rule = rule or AnnRule(enabled=False)
        self.ann_in_block = 0

    def clear_ann(self) -> None:
        self.ann = Queue(rng=self.rng)
        self.ann_in_block = 0

    # --- decisions -----------------------------------------------------
    def _want_ann(self) -> bool:
        r = self.rule
        if not r.enabled or not self.ann.has_tracks():
            return False
        if self.ann_in_block > 0:
            return True
        return self.songs_since_ann >= max(1, r.every_n)

    def _end_block_if_full(self) -> None:
        if self.ann_in_block >= max(1, self.rule.in_a_row):
            self.ann_in_block = 0
            self.songs_since_ann = 0

    def next(self) -> Item | None:
        """Advance to the next item in the program."""
        if self._want_ann():
            idx = self.ann.advance()
            if idx is not None:
                self.ann_in_block += 1
                self._end_block_if_full()
                self.current = Item("announcement", self.ann.ids[idx], idx)
                return self.current
            # Announcement list exhausted (repeat off): carry on with music.
            self.ann_in_block = 0
            self.songs_since_ann = 0
        return self._next_music(count=True)

    def _next_music(self, count: bool) -> Item | None:
        idx = self.music.advance()
        if idx is None:
            self.current = None
            return None
        if count:
            self.songs_since_ann += 1
        self.current = Item("music", self.music.ids[idx], idx)
        return self.current

    def peek(self) -> Item | None:
        """What next() would return, without changing state."""
        if self._want_ann():
            idx = self.ann.peek()
            if idx is not None:
                return Item("announcement", self.ann.ids[idx], idx)
        idx = self.music.peek()
        if idx is None:
            return None
        return Item("music", self.music.ids[idx], idx)

    def peek_music(self) -> Item | None:
        idx = self.music.peek()
        return Item("music", self.music.ids[idx], idx) if idx is not None else None

    def peek_ann(self) -> Item | None:
        idx = self.ann.peek()
        return Item("announcement", self.ann.ids[idx], idx) if idx is not None else None

    def songs_until_ann(self) -> int | None:
        if not self.rule.enabled or not self.ann.has_tracks():
            return None
        if self.ann_in_block > 0:
            return 0
        return max(0, max(1, self.rule.every_n) - self.songs_since_ann)

    # --- manual controls -------------------------------------------------
    def skip_music(self) -> Item | None:
        """User pressed Next on the music player."""
        was_music = self.current is not None and self.current.source == "music"
        if not was_music and self.current is not None:
            # Skipping out of an announcement block ends the block.
            self.ann_in_block = 0
            self.songs_since_ann = 0
        # A skipped song is replaced, so it does not count twice.
        return self._next_music(count=not was_music)

    def prev_music(self) -> Item | None:
        idx = self.music.back()
        if idx is None:
            return None
        self.current = Item("music", self.music.ids[idx], idx)
        return self.current

    def jump_music(self, index: int) -> Item | None:
        was_music = self.current is not None and self.current.source == "music"
        idx = self.music.jump(index)
        if idx is None:
            return None
        if not was_music:
            self.ann_in_block = 0
            self.songs_since_ann = 0
        self.current = Item("music", self.music.ids[idx], idx)
        return self.current

    def play_ann_now(self, index: int | None = None) -> Item | None:
        idx = self.ann.jump(index) if index is not None else self.ann.advance()
        if idx is None:
            return None
        self.ann_in_block = 0
        self.songs_since_ann = 0
        self.current = Item("announcement", self.ann.ids[idx], idx)
        return self.current

    def prev_ann_now(self) -> Item | None:
        idx = self.ann.back()
        if idx is None:
            return None
        self.current = Item("announcement", self.ann.ids[idx], idx)
        return self.current

    # --- persistence -----------------------------------------------------
    def to_dict(self) -> dict[str, Any]:
        return {
            "music": self.music.to_dict(),
            "ann": self.ann.to_dict(),
            "songs_since_ann": self.songs_since_ann,
            "ann_in_block": self.ann_in_block,
        }

    def restore(self, d: dict[str, Any]) -> None:
        if not isinstance(d, dict):
            return
        self.music.restore(d.get("music") or {})
        self.ann.restore(d.get("ann") or {})
        self.songs_since_ann = int(d.get("songs_since_ann") or 0)
        self.ann_in_block = int(d.get("ann_in_block") or 0)
