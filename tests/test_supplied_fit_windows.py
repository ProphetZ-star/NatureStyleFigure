"""Regression checks for the commands sent to Origin, using only the standard library."""
import csv
from pathlib import Path
import tempfile
import unittest

from nature_style import Figure, single


class SuppliedFitWindows(unittest.TestCase):
    def make_figure(self, folder, name, times, fit):
        path = folder / (name + '.csv')
        with path.open('w', newline='') as stream:
            writer = csv.writer(stream)
            writer.writerow(['Time (ps)', 'Observed', 'Fit', 'Residual'])
            for t, f in zip(times, fit):
                writer.writerow([t, -2, f, -2 - f])
        return single('kinetics_fit', path, out=folder / name,
                      fit_from='columns', work_dir=folder / 'work')

    def test_only_origin_page_names_are_reserved(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('TA_001', 'PeakLast'):
                fig = Figure(name, work_dir=root / 'work')
                fig._import(root / (name + '.csv'))
                actual = fig._output_page_name(name)
                self.assertEqual(actual == name, name == 'TA_001')
            fig = self.make_figure(root, 'TA_001', [1, 2, 3], [-1, -2, -3])
            exports = [call['args']['graph_name'] for call in fig.calls if call.get('tool') == 'export_graph']
            self.assertEqual(exports, ['TA_001', 'TA_001'])

    def test_graph_name_does_not_collide_with_imported_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            for name in ('PeakLast', 'LatePeak', 'NSFig1', 'B1'):
                fig = self.make_figure(root, name, [1, 2, 3], [-1, -2, -3])
                exports = [c['args'] for c in fig.calls if c.get('tool') == 'export_graph']
                self.assertEqual(len(exports), 2)
                for job in exports:
                    self.assertNotEqual(job['graph_name'].casefold(), name.casefold())
                    self.assertEqual(Path(job['output_path']).stem, name)

    def test_cross_zero_has_matching_linear_and_log_segments(self):
        with tempfile.TemporaryDirectory() as tmp:
            fig = self.make_figure(Path(tmp), 'TA', [-1, 0, 1, 2, 100, 3000], [-1]*6)
            panel = fig.panels[0]
            self.assertEqual(panel.kind, 'split_residual')
            rects = fig._layer_rects(panel)
            self.assertEqual([r[::2] for r in rects[:2]], [r[::2] for r in rects[2:]])
            for left, right in [panel.graphs[:2], panel.graphs[2:]]:
                self.assertEqual(fig._logax[left, 0][0], 0)
                self.assertGreater(fig._logax[right, 0][0], 0)

    def test_fit_with_no_positive_times_uses_linear_axes(self):
        with tempfile.TemporaryDirectory() as tmp:
            fig = self.make_figure(Path(tmp), 'Early', [-3, -2, -1], [-1]*3)
            self.assertEqual(fig.panels[0].kind, 'residual')
            for graph in fig.panels[0].graphs:
                self.assertEqual(fig._logax[graph, 0], (0, 0))
