from nature_style import single


def test_signed_repeated_points(tmp_path):
    data = tmp_path / 'series.csv'
    data.write_text('power,value\n0,-3\n1,-4\n1,-2\n')
    fig = single('series_trend', data, xtitle='Power (mW)', ytitle='Amplitude',
                 out=tmp_path / 'Series', work_dir=tmp_path / 'work')
    panel, = fig.panels
    graph, = panel.graphs
    assert fig._logax[graph, 0][0] == 0


def test_sparse_uncertainties_keep_every_observation(tmp_path):
    import csv
    data = tmp_path / 'series.csv'
    data.write_text('X,Y,Y_local_SE\n0,-3,1\n1,-4,nan\n1,-2,5\n')
    work = tmp_path / 'work'
    fig = single('series_trend', data, out=tmp_path/'Series', work_dir=work)
    assert 'set_column_designations' in str(fig.calls) and 'XYE' in str(fig.calls)
    assert '!(1,2,3,)' in str(fig.calls)  # explicit x, y, y error, empty x error
    with next(work.glob('*_with_SE.csv')).open() as f:
        assert list(csv.reader(f))[1:] == [['0.0','-3.0','1.0'],['1.0','-2.0','5.0']]
    with next(work.glob('*_without_SE.csv')).open() as f:
        assert list(csv.reader(f))[1:] == [['1.0','-4.0']]


def test_no_error_values_and_invalid_error(tmp_path):
    import pytest
    data = tmp_path / 'series.csv'
    data.write_text('X,Y,Y_round_SE\n0,1,nan\n2,2,nan\n')
    fig = single('series_trend', data, out=tmp_path/'Series', work_dir=tmp_path/'work')
    assert 'set_column_designations' not in str(fig.calls)
    assert '!(1,2,3,)' not in str(fig.calls)
    data.write_text('X,Y,Y_round_SE\n0,1,-1\n2,2,1\n')
    with pytest.raises(ValueError):
        single('series_trend', data, out=tmp_path/'Bad', work_dir=tmp_path/'work')
