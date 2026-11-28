from pathlib import Path

import pytest

from scripts import manage_multiyear_storage_stage as stages


def test_v04_inputs_evidence_staging_and_release_are_counted(tmp_path, monkeypatch):
    monkeypatch.setattr(stages, 'BASE', tmp_path)
    monkeypatch.setattr(stages, 'RELEASE', tmp_path/'releases/old')
    files = {'workspaces/new/v04-inputs/data.sqlite':11,
        'workspaces/new/v04-evidence/source.pdf':13,
        'workspaces/new/workspace.sqlite3-wal':17,
        'workspaces/new/.v04-partition-test.sqlite':19,
        'workspaces/new/research-details/.staging-test/chunk.gz':23,
        'releases/v04-final/archive.zip':29,
        'releases/v04-final/build-temporary/intermediate':31}
    for name,size in files.items():
        path=tmp_path/name;path.parent.mkdir(parents=True,exist_ok=True);path.write_bytes(b'x'*size)
    result=stages.category_reading()
    assert result['normalised_and_results']['bytes']==11+13+17+23
    assert result['temporary']['bytes']==19+23+31
    assert result['backup']['bytes']==29+31


def test_new_release_app_links_count_link_only_and_cannot_escape(tmp_path, monkeypatch):
    monkeypatch.setattr(stages,'BASE',tmp_path)
    monkeypatch.setattr(stages,'RELEASE',tmp_path/'releases/old')
    app=tmp_path/'releases/v04-final/Test.app';app.mkdir(parents=True)
    (app/'binary').write_bytes(b'bytes')
    link=app/'alias';link.symlink_to('binary')
    result=stages.measure([str(app)],allow_app_links=True)
    assert result['bytes']==5+link.lstat().st_size
    link.unlink();link.symlink_to(tmp_path/'outside')
    (tmp_path/'outside').write_bytes(b'outside')
    with pytest.raises(ValueError,match='SYMLINK'):
        stages.measure([str(app)],allow_app_links=True)


def test_app_build_tree_counts_in_temporary_and_backup(tmp_path, monkeypatch):
    monkeypatch.setattr(stages,'BASE',tmp_path)
    monkeypatch.setattr(stages,'RELEASE',tmp_path/'releases/old')
    (tmp_path/'workspaces').mkdir()
    app=tmp_path/'releases/v04-final/build-temporary/Test.app';app.mkdir(parents=True)
    (app/'binary').write_bytes(b'bytes')
    link=app/'alias';link.symlink_to('binary')
    result=stages.category_reading()
    assert result['temporary']['bytes']==result['backup']['bytes']==5+link.lstat().st_size
