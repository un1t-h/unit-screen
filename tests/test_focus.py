"""Regression tests. No GPU, physical console or network connection needed."""
import unittest
from unittest.mock import patch

import focus as screen


def panel(t, rx, tx, packets):
    rates = {'rx': rx, 'tx': tx}
    counts = {(key, field): 0 for key in rates for field in ('bytes', 'errors', 'dropped')}
    net = (True, 100, counts, rates, {'rx': packets, 'tx': packets + 1},
           {'rx': 0, 'tx': 0}, 'full')
    memory = (8 * screen.Gi, 32 * screen.Gi, 0, 0)
    data = ([10] * 25, 45, {}, memory, net, [None, None], ['active'] * 6, [], 300, [])
    screen.history(t, 0, rx, tx)
    with patch.object(screen.time, 'monotonic', return_value=t):
        return screen.render(160, 45, data)


class FocusTest(unittest.TestCase):
    def setUp(self):
        for state in (screen.cache, screen.raw, screen.HIST, screen.previous):
            state.clear()
        screen.gpu_stats = None

    def test_digits_and_units_only(self):
        # Both values cross the Kbit/Mbit boundary during a single display interval.
        a = panel(10, 10_000, 20_000, 50)
        b = panel(10.05, 300_000, 400_000, 55)
        c = panel(10.21, 300_000, 400_000, 55)
        for y in (6, 15):
            def digits(frame):
                return [line[83:109] for line in frame.cells[y+2:y+6]]

            def units(frame):
                return frame.cells[y][97:103]

            self.assertEqual(digits(a), digits(b))
            self.assertEqual(units(a), units(b))
            self.assertNotEqual(digits(b), digits(c))
            self.assertNotEqual(units(b), units(c))
            self.assertNotEqual(a.cells[y+7][111:131], b.cells[y+7][111:131])  # packets
            self.assertNotEqual(a.cells[y+7][93:102], b.cells[y+7][93:102])    # utilization
            self.assertNotEqual(a.cells[y][130:156], b.cells[y][130:156])      # peak

        self.assertEqual(screen.HIST['rx'][-1], 300_000)
        self.assertEqual(screen.HIST['tx'][-1], 400_000)
        self.assertNotEqual(a.cells[8:12], b.cells[8:12])  # chart

    def test_loss_and_recovery_bypass_delay(self):
        old = {'rx': 100, 'tx': 200}
        gap = {'rx': None, 'tx': None}
        new = {'rx': 500, 'tx': 600}
        self.assertEqual(screen.large_speeds(old, 10), old)
        self.assertEqual(screen.large_speeds(gap, 10.01), gap)
        self.assertEqual(screen.large_speeds(new, 10.02), new)

    def test_twenty_frames_five_readouts(self):
        readouts = [
            screen.large_speeds({'rx': i, 'tx': i * 2}, 10 + i * .05)
            for i in range(20)
        ]
        self.assertEqual(len({p['rx'] for p in readouts}), 5)
        self.assertEqual(len({p['tx'] for p in readouts}), 5)

    def test_rolling_window(self):
        for i in range(2001):
            screen.history(i / 20, 42, 500 if i == 1500 else 20, 10)
        self.assertEqual(len(screen.HIST['rx']), 45)
        self.assertEqual(max(screen.HIST['rx']), 500)
        self.assertEqual(screen.gpu_stats, (42, 42))
        screen.history(200, None, None, None)
        self.assertFalse(any(screen.HIST['rx']))
        self.assertIsNone(screen.gpu_stats)

    def test_load_and_raid(self):
        self.assertEqual(screen.tone(30), screen.GREEN)
        self.assertEqual(screen.tone(31), screen.BRIGHT)
        self.assertEqual(screen.tone(85), screen.RED)
        self.assertEqual(screen.tone(None), screen.MUTED)
        disks = [None, (123, 123, [], (1, 2, 'recover', 'raid1'), False)]
        self.assertEqual(screen.raid_label(disks)[1], screen.RED)


if __name__ == '__main__':
    unittest.main()
