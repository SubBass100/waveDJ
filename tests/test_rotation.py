import random

from autodj.rotation import AnnRule, Queue, Rotation


def seq(rot: Rotation, n: int) -> list[str]:
    out = []
    for _ in range(n):
        it = rot.next()
        out.append("-" if it is None else ("M" if it.source == "music" else "A") + str(it.track_id))
    return out


def make(music, ann, every=3, row=1, enabled=True, shuffle=False):
    r = Rotation(rng=random.Random(1))
    r.load_music(music, shuffle, True)
    r.load_ann(ann, False, True, AnnRule(enabled, every, row))
    return r


def test_every_n_songs_one_announcement():
    r = make([1, 2, 3, 4], [100, 101], every=2)
    assert seq(r, 9) == ["M1", "M2", "A100", "M3", "M4", "A101", "M1", "M2", "A100"]


def test_in_a_row():
    r = make([1, 2, 3], [100, 101, 102], every=3, row=2)
    assert seq(r, 10) == ["M1", "M2", "M3", "A100", "A101", "M1", "M2", "M3", "A102", "A100"]


def test_disabled_or_empty_announcements():
    r = make([1, 2], [100], every=1, enabled=False)
    assert seq(r, 4) == ["M1", "M2", "M1", "M2"]
    r = make([1, 2], [], every=1)
    assert seq(r, 3) == ["M1", "M2", "M1"]


def test_no_repeat_ends():
    r = Rotation()
    r.load_music([1, 2], False, False)
    assert seq(r, 3) == ["M1", "M2", "-"]


def test_songs_until_and_peek():
    r = make([1, 2, 3], [100], every=2)
    assert r.songs_until_ann() == 2
    r.next()
    assert r.songs_until_ann() == 1
    r.next()
    assert r.songs_until_ann() == 0
    p = r.peek()
    assert p.source == "announcement" and p.track_id == 100
    assert r.next().track_id == 100  # peek did not change state


def test_skip_music_does_not_double_count():
    r = make([1, 2, 3, 4, 5], [100], every=2)
    r.next()  # M1 (1 song)
    r.skip_music()  # M2 replaces M1 -> still 1
    assert r.songs_until_ann() == 1
    assert seq(r, 2) == ["M3", "A100"]


def test_skip_out_of_announcement_resets_block():
    r = make([1, 2, 3], [100, 101], every=1, row=2)
    assert seq(r, 2) == ["M1", "A100"]
    it = r.skip_music()  # leave block early
    assert it.track_id == 2
    assert r.songs_until_ann() == 0  # 1 song played since reset -> due
    assert seq(r, 1) == ["A101"]


def test_play_now_resets_counter():
    r = make([1, 2, 3], [100, 101], every=2)
    r.next()
    it = r.play_ann_now()
    assert it.track_id == 100
    assert seq(r, 3) == ["M2", "M3", "A101"]


def test_prev_music():
    r = make([1, 2, 3], [], every=5)
    seq(r, 3)
    assert r.prev_music().track_id == 2
    assert r.next().track_id == 3


def test_shuffle_plays_all_once_per_cycle():
    r = make(list(range(1, 21)), [], shuffle=True)
    first = [r.next().track_id for _ in range(20)]
    assert sorted(first) == list(range(1, 21))
    second = [r.next().track_id for _ in range(20)]
    assert sorted(second) == list(range(1, 21))
    assert first[-1] != second[0]


def test_set_tracks_keeps_current_track():
    q = Queue([10, 20, 30, 40])
    q.advance(); q.advance()  # current = 20
    q.set_tracks([5, 10, 20, 30, 40])
    assert q.current_id() == 20
    assert q.ids[q.peek()] == 30


def test_set_tracks_current_removed():
    q = Queue([10, 20, 30, 40])
    q.advance(); q.advance()  # current = 20
    q.set_tracks([10, 30, 40])
    assert q.ids[q.advance()] == 30


def test_set_tracks_shuffle_keeps_history():
    q = Queue(list(range(10)), shuffle=True, rng=random.Random(3))
    played = [q.ids[q.advance()] for _ in range(4)]
    q.set_tracks(list(range(12)))  # two new tracks added
    rest = [q.ids[q.advance()] for _ in range(8)]
    assert sorted(played + rest) == list(range(12))
    assert q.current_id() == rest[-1]


def test_jump_and_persistence():
    r = make([1, 2, 3, 4], [100], every=10)
    r.next()
    assert r.jump_music(2).track_id == 3
    d = r.to_dict()
    r2 = make([1, 2, 3, 4], [100], every=10)
    r2.restore(d)
    assert r2.music.current_id() == 3
    assert r2.next().track_id == 4


def test_restore_with_changed_ids():
    r = make([1, 2, 3, 4], [], every=10)
    r.next(); r.next()
    d = r.to_dict()
    r2 = make([0, 1, 2, 3, 4], [], every=10)
    r2.restore(d)
    assert r2.music.current_id() == 2
