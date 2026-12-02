# -*- coding: utf-8 -*-
# This file is part of Ecotaxa, see license.md in the application root directory for license informations.
# Copyright (C) 2015-2026  Picheral, Colin, Irisson (UPMC-CNRS)
#
import io
import os
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from FS.Vault import Vault


def _make_mock_response(status_code: int, chunks=None, iter_exc=None):
    resp = MagicMock()
    resp.status_code = status_code
    resp.__enter__.return_value = resp
    resp.__exit__.return_value = False
    if iter_exc is not None:

        def _failing_iter(_chunk_size):
            yield b"partial"
            raise iter_exc

        resp.iter_content.side_effect = _failing_iter
    else:
        resp.iter_content.return_value = iter(chunks or [])
    return resp


def test_ensure_there_closes_response_and_sets_timeout_on_non_200(tmp_path):
    vault = Vault(str(tmp_path))
    target = tmp_path / "0000" / "0001.jpg"
    mock_resp = _make_mock_response(404)

    with patch("requests.get", return_value=mock_resp) as mock_get:
        res = vault.ensure_there(target, "0000/0001.jpg")

    assert res is False
    assert not target.exists()
    assert mock_get.call_args.kwargs.get("timeout") is not None
    assert mock_resp.__exit__.called or mock_resp.close.called


def test_ensure_there_cleans_temp_file_and_closes_response_on_iter_error(tmp_path):
    vault = Vault(str(tmp_path))
    target = tmp_path / "0000" / "0002.jpg"
    mock_resp = _make_mock_response(200, iter_exc=RuntimeError("stream broken"))

    created_tmp_files = []
    orig_named_tmp = __import__("tempfile").NamedTemporaryFile
    orig_mktemp = __import__("tempfile").mktemp

    def _track_named_tmp(*args, **kwargs):
        f = orig_named_tmp(*args, **kwargs)
        created_tmp_files.append(Path(f.name))
        return f

    def _track_mktemp(*args, **kwargs):
        p = orig_mktemp(*args, **kwargs)
        created_tmp_files.append(Path(p))
        return p

    with (
        patch("requests.get", return_value=mock_resp) as mock_get,
        patch("tempfile.NamedTemporaryFile", side_effect=_track_named_tmp),
        patch("tempfile.mktemp", side_effect=_track_mktemp),
    ):
        with pytest.raises(RuntimeError, match="stream broken"):
            vault.ensure_there(target, "0000/0002.jpg")

    assert mock_get.call_args.kwargs.get("timeout") is not None
    assert mock_resp.__exit__.called or mock_resp.close.called
    assert len(created_tmp_files) == 1
    assert not created_tmp_files[0].exists()


def test_ensure_there_downloads_stores_and_cleans_up(tmp_path):
    vault = Vault(str(tmp_path))
    target = tmp_path / "0000" / "0003_mini.jpg"
    mock_resp = _make_mock_response(200, chunks=[b"abc", b"def"])

    created_tmp_files = []
    orig_named_tmp = __import__("tempfile").NamedTemporaryFile

    def _track_named_tmp(*args, **kwargs):
        f = orig_named_tmp(*args, **kwargs)
        created_tmp_files.append(Path(f.name))
        return f

    with (
        patch("requests.get", return_value=mock_resp) as mock_get,
        patch("tempfile.NamedTemporaryFile", side_effect=_track_named_tmp),
    ):
        res = vault.ensure_there(target, "0000/0003_mini.jpg")

    assert res is False
    assert mock_get.call_args.kwargs.get("timeout") is not None
    assert mock_resp.__exit__.called or mock_resp.close.called
    assert target.exists()
    assert target.read_bytes() == b"abcdef"
    assert len(created_tmp_files) == 1
    assert not created_tmp_files[0].exists()


def test_ensure_there_cleans_temp_file_on_store_error(tmp_path):
    vault = Vault(str(tmp_path))
    target = tmp_path / "0000" / "0004.jpg"
    mock_resp = _make_mock_response(200, chunks=[b"abc"])

    created_tmp_files = []
    orig_named_tmp = __import__("tempfile").NamedTemporaryFile

    def _track_named_tmp(*args, **kwargs):
        f = orig_named_tmp(*args, **kwargs)
        created_tmp_files.append(Path(f.name))
        return f

    with (
        patch("requests.get", return_value=mock_resp),
        patch("tempfile.NamedTemporaryFile", side_effect=_track_named_tmp),
        patch.object(vault, "store_image", side_effect=OSError("disk full")),
    ):
        with pytest.raises(OSError, match="disk full"):
            vault.ensure_there(target, "0000/0004.jpg")

    assert mock_resp.__exit__.called or mock_resp.close.called
    assert len(created_tmp_files) == 1
    assert not created_tmp_files[0].exists()


def test_store_image_stream_writes_via_part_and_replaces(tmp_path):
    vault = Vault(str(tmp_path))
    orig_replace = os.replace
    seen_replace = []

    def _spy_replace(src, dst):
        src_p = Path(src)
        dst_p = Path(dst)
        seen_replace.append((src_p.name, dst_p.name, src_p.read_bytes(), dst_p.exists()))
        orig_replace(src, dst)

    with patch("FS.Vault.os.replace", side_effect=_spy_replace):
        sub_path = vault.store_image_stream(
            io.BytesIO(b"img-bytes"), ".jpg", 123, mini=False
        )

    assert sub_path == "0000/0123.jpg"
    assert seen_replace == [("0123.jpg.part", "0123.jpg", b"img-bytes", False)]
    final_path = tmp_path / "0000" / "0123.jpg"
    part_path = tmp_path / "0000" / "0123.jpg.part"
    assert final_path.read_bytes() == b"img-bytes"
    assert not part_path.exists()


def test_store_image_stream_cleans_part_on_stream_failure(tmp_path):
    vault = Vault(str(tmp_path))

    class FailingStream(io.RawIOBase):
        def __init__(self):
            self._calls = 0

        def readable(self):
            return True

        def read(self, size=-1):
            self._calls += 1
            if self._calls == 1:
                return b"partial"
            raise RuntimeError("stream interrupted")

    with pytest.raises(RuntimeError, match="stream interrupted"):
        vault.store_image_stream(FailingStream(), ".png", 124, mini=True)

    assert not (tmp_path / "0000" / "0124_mini.png").exists()
    assert not (tmp_path / "0000" / "0124_mini.png.part").exists()
