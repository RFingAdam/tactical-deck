"""Haven FX loudness tool on short synthetic signals."""
import haven_loudness as hl
import numpy as np
import pytest


def sine(amp, seconds=3.0, freq=997.0):
    t = np.arange(int(seconds * hl.RATE)) / hl.RATE
    return (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32)


def noise(rms, seconds=3.0):
    return (np.random.default_rng(1).standard_normal(int(seconds * hl.RATE)) * rms).astype(np.float32)


@pytest.mark.parametrize("signal", [sine(0.9), sine(0.01), noise(0.4), noise(0.006)],
                         ids=["loud-sine", "quiet-sine", "loud-noise", "quiet-noise"])
def test_normalize_hits_target_under_ceiling(signal):
    y, info = hl.normalize(signal)
    assert hl.peak(y) <= hl.DEFAULT_CEILING + 1e-6
    assert abs(hl.integrated_lufs(y) - hl.DEFAULT_LUFS) <= 0.6
    assert info["peak_after"] == hl.peak(y)


def test_limit_leaves_audio_under_ceiling_untouched():
    x = sine(0.2)
    y = hl.limit(x, hl.DEFAULT_CEILING)
    assert np.array_equal(x, y)
    assert y is not x


def test_down_only_never_boosts():
    x = sine(0.005)
    y, info = hl.normalize(x, down_only=True)
    assert info["gain_db"] <= 0
    assert np.array_equal(x, y)


def test_down_only_still_turns_loud_audio_down():
    y, info = hl.normalize(sine(0.9), down_only=True)
    assert info["gain_db"] < 0
    assert abs(hl.integrated_lufs(y) - hl.DEFAULT_LUFS) <= 0.6


def test_boost_is_capped_at_24_db():
    _, info = hl.normalize(sine(0.001))
    assert info["gain_db"] == 24.0
    assert info["lufs_after"] < hl.DEFAULT_LUFS - 6
