"""Time-axis choices and palettes passed in by a caller (e.g. UltraSpecFlow keeps the on-screen settings)."""
import csv
from pathlib import Path
import struct
import tempfile
import unittest

from nature_style import single, write_pal


def write(path, header, rows):
    with path.open('w', newline='') as stream:
        writer = csv.writer(stream)
        writer.writerow(header)
        writer.writerows(rows)
    return path


def cmaps(fig):
    return [c['args']['command'] for c in fig.calls if 'layer.cmap.load' in str(c.get('args', {}).get('command', ''))]


class TimeAxisAndPalette(unittest.TestCase):
    def map_file(self, root):
        times = [-1, -0.5, 0, 0.5, 1, 5, 50, 500]
        return write(root / 'map.csv', ['Delay (ps)', '500', '550', '600'],
                     [[t, 1 + t * 0.001, 2, 3] for t in times])

    def test_map_log_axis_is_unchanged_by_default(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fig = single('ta_map', self.map_file(root), out=root / 'a', work_dir=root / 'work')
            graph = fig.panels[0].graphs[0]
            self.assertGreater(fig._logax[graph, 0][1], 0)
            self.assertTrue(all('Viridis.PAL' in code for code in cmaps(fig)))

    def test_map_linear_axis_and_palette(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fig = single('ta_map', self.map_file(root), out=root / 'b', work_dir=root / 'work',
                         time_axis='linear', palette=['#000000', '#ff0000', '#ffffff'])
            graph = fig.panels[0].graphs[0]
            self.assertEqual(fig._logax[graph, 0], (0, 0))
            codes = cmaps(fig)
            self.assertEqual(len(codes), 2)            # the map and its colour bar
            pal = Path(codes[0].split('layer.cmap.load("')[1].split('")')[0])
            data = pal.read_bytes()
            self.assertEqual((data[:4], data[8:16], len(data)), (b'RIFF', b'PAL data', 1048))
            self.assertEqual(struct.unpack('<HH', data[20:24]), (0x300, 256))
            self.assertEqual((data[24:27], data[24 + 255 * 4:24 + 255 * 4 + 3]), (b'\0\0\0', b'\xff\xff\xff'))

    def test_write_pal_interpolates_between_stops(self):
        with tempfile.TemporaryDirectory() as tmp:
            data = write_pal(Path(tmp) / 'p.pal', [(0, 0, 0), (255, 255, 255)]).read_bytes()
            self.assertEqual(data[24 + 128 * 4], 128)
            with self.assertRaises(ValueError):
                write_pal(Path(tmp) / 'q.pal', ['#000000'])

    def test_lines_on_a_log_x_axis(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            files = [write(root / f'{w} nm.csv', ['Delay (ps)', 'y'], [[t, t] for t in (-1, 0, 0.5, 3, 800)])
                     for w in (500, 600)]
            fig = single('spectra_lines', files, ['500', '600'], out=root / 'c', work_dir=root / 'work', xlog=True)
            graph = fig.panels[0].graphs[0]
            self.assertGreater(fig._logax[graph, 0][0], 0)
            linear = single('spectra_lines', files, ['500', '600'], out=root / 'd', work_dir=root / 'work')
            self.assertEqual(linear._logax[linear.panels[0].graphs[0], 0][0], 0)

    def test_supplied_fit_follows_the_time_axis(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = write(root / 'fit.csv', ['Time (ps)', 'Observed', 'Fit', 'Residual'],
                         [[t, -2, -1, -1] for t in (-1, 0, 1, 2, 100, 3000)])
            kinds = {}
            for axis in (None, 'linear', 'log', 'linlog'):
                fig = single('kinetics_fit', path, out=root / f'e{axis}', work_dir=root / 'work',
                             fit_from='columns', time_axis=axis)
                panel = fig.panels[0]
                kinds[axis] = (panel.kind, fig._logax[panel.graphs[0], 0][0] > 0)
            self.assertEqual(kinds, {None: ('split_residual', False), 'linear': ('residual', False),
                                     'log': ('residual', True), 'linlog': ('split_residual', False)})


if __name__ == '__main__':
    unittest.main()
