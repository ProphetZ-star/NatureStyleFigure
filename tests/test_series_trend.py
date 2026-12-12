from nature_style import single


def test_signed_repeated_points(tmp_path):
    data = tmp_path / 'series.csv'
    data.write_text('power,value\n0,-3\n1,-4\n1,-2\n')
    fig = single('series_trend', data, xtitle='Power (mW)', ytitle='Amplitude',
                 out=tmp_path / 'Series', work_dir=tmp_path / 'work')
    panel, = fig.panels
    graph, = panel.graphs
    assert fig._logax[graph, 0][0] == 0
