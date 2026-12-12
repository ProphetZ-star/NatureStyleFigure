import tempfile
import unittest
from pathlib import Path
from nature_style import single


class SpectralPeakFit(unittest.TestCase):
    def test_signed_components_and_linear_axes(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            data = root/'Peaks.csv'
            data.write_text('Energy (eV),Observed,Fit,Residual,Peak1,Peak2\n'
                            '0.1,2.1,2,0.1,3,-1\n1,-1.2,-1,-0.2,1,-2\n4,0,0,0,0,0\n')
            fig = single('spectral_peak_fit', data, out=root/'Peaks', work_dir=root/'work')
            panel, = fig.panels
            self.assertEqual(panel.kind, 'residual')
            self.assertEqual(len(panel.graphs), 2)
            for graph in panel.graphs:
                self.assertEqual(fig._logax[graph, 0][0], 0)
            for name in ('Peak1', 'Peak2', 'Fit', 'residual'):
                self.assertTrue(list((root/'work').glob('*_' + name + '*.csv')))
