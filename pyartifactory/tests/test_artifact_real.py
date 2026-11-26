from __future__ import annotations

import logging
import tempfile
from pathlib import Path

import pytest

from pyartifactory import Artifactory
from pyartifactory.exception import ArtifactNotFoundError, BadPropertiesError, PropertyNotFoundError
from pyartifactory.models.artifact import (ArtifactFileInfoResponse, ArtifactFolderInfoResponse,
                                           ArtifactListFileResponse, ArtifactListFolderResponse,
                                           ArtifactListResponse)
from pyartifactory.tests.base_test_real import TestBaseReal


class TestArtifactsReal(TestBaseReal):

    # TODO: move to test data repositories from data.py -> class TestData -> repo name: py_test-generic
    # all artifacts created by the tests are placed below this folder and removed afterward
    TEST_ROOT = "test-generic/py_test_artifacts"

    def _cleanup_folder(self, folder: str) -> None:
        try:
            self._client.artifacts.delete(folder)
        except ArtifactNotFoundError:
            pass

    def _deploy_test_file(self,
                          name: str,
                          content: bytes,
                          properties: dict[str, list[str]] | None = None) -> str:
        """
        Deploys a small file into an own folder per test, the folder will be removed after the test.
        :return: artifact path of the deployed file
        """
        folder = f"{self.TEST_ROOT}/{self._testMethodName}"
        self.addCleanup(self._cleanup_folder, folder)
        artifact_path = f"{folder}/{name}"
        with tempfile.TemporaryDirectory() as tmp_dir:
            local_file = Path(tmp_dir) / name
            local_file.write_bytes(content)
            self._client.artifacts.deploy(local_file_location=local_file,
                                          artifact_path=artifact_path,
                                          properties=properties)
        return artifact_path

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.logger.info("setting up the test class for TestArtifactsReal")
        cls.logger = logging.getLogger("pyartifactory_artifact_real")
        cls._client: Artifactory = TestArtifactsReal.CLIENT_DEFAULT

    @classmethod
    def tearDownClass(cls):
        # remove the (empty) root folder of the test artifacts, otherwise test_01 counts it as additional folder
        try:
            cls._client.artifacts.delete(cls.TEST_ROOT)
        except ArtifactNotFoundError:
            pass
        super().tearDownClass()

    @pytest.mark.order(1)
    def test_01_list_artifacts(self) -> None:
        """
        Just list artifacts in a repository and check if the response is valid.
        Options are "listFolders", "deep", "depth", "includeRootPath", ...
        """
        self.logger.info("start test list_artifacts")
        client: Artifactory = self._client
        # IMPORTANT: the path needs to be a folder path, not an artifact path.
        artifact_list: ArtifactListResponse = client.artifacts.list(
            artifact_path="test-generic/",
            list_folders=True,
            recursive=False,
            depth=1)

        from pyartifactory.tests.test_aql_real import TestAQLReal
        files_map, folders_map = TestAQLReal.create_files_map(artifact_list)
        self.assertEqual(len(files_map), 1, "Expected 1 file in the artifact list")
        self.assertEqual(len(folders_map), 2, "Expected 2 folders in the artifact list")
        self.assertIn("/resetRancherNode.sh", files_map, "Expected /resetRancherNode.sh in the artifact list")
        print(f"Files: {files_map}")
        print(f"Folders: {folders_map}")

    @pytest.mark.order(5)
    def test_02_load_and_store_artefact(self) -> None:
        """
        Uploads and file and downloads it again to check if the file is the same.
        """
        self.logger.info("start test load_and_store_artefact")
        with tempfile.TemporaryDirectory() as tmp_dir:
            local_file: Path = self._client.artifacts.retrieve(repo_key="test-generic",
                                                               file_path="resetRancherNode.sh",
                                                               local_directory_path=tmp_dir)
            self.assertEqual(local_file, Path(tmp_dir) / "resetRancherNode.sh")
            self.assertTrue(local_file.is_file(), "retrieved file does not exist")
            self.assertGreater(local_file.stat().st_size, 0, "retrieved file is empty")

    @pytest.mark.order(6)
    def test_03_retrieve_not_existing_artefact(self) -> None:
        self.logger.info("start test retrieve_not_existing_artefact")
        with tempfile.TemporaryDirectory() as tmp_dir:
            with self.assertRaises(ArtifactNotFoundError):
                self._client.artifacts.retrieve(repo_key="test-generic",
                                                file_path="does/not/exist.txt",
                                                local_directory_path=tmp_dir)
            self.assertFalse((Path(tmp_dir) / "exist.txt").exists(), "no file must be left behind")

    @pytest.mark.order(7)
    def test_04_deploy_download_delete_artefact(self) -> None:
        """
        Deploys a file, downloads it again (old download API via stream), compares the content and deletes it.
        """
        self.logger.info("start test deploy_download_delete_artefact")
        test_folder = "test-generic/py_test"
        artifact_path = f"{test_folder}/deploy_download_delete.txt"
        content = b"pyartifactory deploy/download/delete test\n"
        with tempfile.TemporaryDirectory() as upload_dir, tempfile.TemporaryDirectory() as download_dir:
            local_upload = Path(upload_dir) / "deploy_download_delete.txt"
            local_upload.write_bytes(content)
            self._client.artifacts.deploy(local_file_location=local_upload, artifact_path=artifact_path)
            try:
                local_file = self._client.artifacts.download(artifact_path=artifact_path,
                                                             local_directory_path=download_dir)
                self.assertEqual(local_file.read_bytes(), content, "downloaded content differs")
            finally:
                self._client.artifacts.delete(artifact_path)
                # deleting a file leaves its (now empty) folder behind, remove it as well
                self._client.artifacts.delete(test_folder)

            with self.assertRaises(ArtifactNotFoundError):
                self._client.artifacts.delete(artifact_path)




    @pytest.mark.order(8)
    def test_05_info_file_and_folder(self) -> None:
        self.logger.info("start test info_file_and_folder")
        content = b"info test\n"
        artifact_path = self._deploy_test_file("info.txt", content)

        file_info = self._client.artifacts.info(artifact_path)
        self.assertIsInstance(file_info, ArtifactFileInfoResponse)
        self.assertEqual(file_info.repo, "test-generic")
        self.assertEqual(file_info.size, len(content))

        folder_info = self._client.artifacts.info(artifact_path.rsplit("/", 1)[0])
        self.assertIsInstance(folder_info, ArtifactFolderInfoResponse)
        self.assertIn("/info.txt", [child.uri for child in folder_info.children])

        with self.assertRaises(ArtifactNotFoundError):
            self._client.artifacts.info(f"{self.TEST_ROOT}/does/not/exist.txt")
        with self.assertRaises(ArtifactNotFoundError):
            self._client.artifacts.list(f"{self.TEST_ROOT}/does/not/exist")

    @pytest.mark.order(9)
    def test_06_deploy_with_properties_and_read_properties(self) -> None:
        self.logger.info("start test deploy_with_properties_and_read_properties")
        artifact_path = self._deploy_test_file("props.txt", b"properties test\n",
                                               properties={"team": ["devops"], "stage": ["dev", "test"]})

        all_props = self._client.artifacts.properties(artifact_path)
        self.assertEqual(all_props.properties.get("team"), ["devops"])
        self.assertCountEqual(all_props.properties.get("stage", []), ["dev", "test"])

        filtered = self._client.artifacts.properties(artifact_path, ["team"])
        self.assertEqual(filtered.properties, {"team": ["devops"]})

        with self.assertRaises(PropertyNotFoundError):
            self._client.artifacts.properties(artifact_path, ["does-not-exist"])
        with self.assertRaises(ArtifactNotFoundError):
            self._client.artifacts.properties(f"{self.TEST_ROOT}/does/not/exist.txt")
        with self.assertRaises(ArtifactNotFoundError):
            self._client.artifacts.properties(f"{self.TEST_ROOT}/does/not/exist.txt", ["team"])

    @pytest.mark.order(10)
    def test_07_set_and_update_properties(self) -> None:

        self.logger.info("start test set_and_update_properties")
        artifact_path = self._deploy_test_file("set_props.txt", b"set properties test\n")

        result = self._client.artifacts.set_properties(artifact_path, {"team": ["devops"], "stage": ["dev", "test"]})
        self.assertEqual(result.properties.get("team"), ["devops"])
        self.assertCountEqual(result.properties.get("stage", []), ["dev", "test"])

        result = self._client.artifacts.update_properties(artifact_path, {"team": ["platform"], "owner": ["ow"]})
        self.assertEqual(result.properties.get("team"), ["platform"])
        self.assertEqual(result.properties.get("owner"), ["ow"])
        self.assertCountEqual(result.properties.get("stage", []), ["dev", "test"], "update must keep other properties")

        with self.assertRaises(ArtifactNotFoundError):
            self._client.artifacts.set_properties(f"{self.TEST_ROOT}/does/not/exist.txt", {"a": ["b"]})

        # Artifactory rejects property keys with forbidden characters (e.g. space, "!", "(", "#") with 400
        for invalid_key in ("key space", "key!"):
            with self.assertRaises(BadPropertiesError, msg=f"set_properties must reject key {invalid_key!r}"):
                self._client.artifacts.set_properties(artifact_path, {invalid_key: ["value"]})
            with self.assertRaises(BadPropertiesError, msg=f"update_properties must reject key {invalid_key!r}"):
                self._client.artifacts.update_properties(artifact_path, {invalid_key: ["value"]})

        # rejected requests must not have changed the existing properties
        unchanged = self._client.artifacts.properties(artifact_path)
        self.assertEqual(unchanged.properties.get("team"), ["platform"])
        self.assertNotIn("key space", unchanged.properties)
        self.assertNotIn("key!", unchanged.properties)

    @pytest.mark.order(11)
    def test_08_stats(self) -> None:
        self.logger.info("start test stats")
        artifact_path = self._deploy_test_file("stats.txt", b"stats test\n")
        repo_key, file_path = artifact_path.split("/", 1)

        stats = self._client.artifacts.stats(artifact_path)
        self.assertEqual(stats.downloadCount, 0)

        with tempfile.TemporaryDirectory() as tmp_dir:
            self._client.artifacts.retrieve(repo_key=repo_key, file_path=file_path, local_directory_path=tmp_dir)

        stats = self._client.artifacts.stats(artifact_path)
        self.assertEqual(stats.downloadCount, 1)

        with self.assertRaises(ArtifactNotFoundError):
            self._client.artifacts.stats(f"{self.TEST_ROOT}/does/not/exist.txt")

    @pytest.mark.order(12)
    def test_09_copy_and_move(self) -> None:
        self.logger.info("start test copy_and_move")
        artifact_path = self._deploy_test_file("source.txt", b"copy and move test\n")
        folder = artifact_path.rsplit("/", 1)[0]
        copy_path = f"{folder}/copy/source.txt"
        move_path = f"{folder}/moved/source.txt"

        # dry run must not create anything
        self._client.artifacts.copy(artifact_path, copy_path, dryrun=True)
        with self.assertRaises(ArtifactNotFoundError):
            self._client.artifacts.info(copy_path)

        copied = self._client.artifacts.copy(artifact_path, copy_path)
        self.assertEqual(copied.path, "/" + copy_path.split("/", 1)[1])
        self._client.artifacts.info(artifact_path)  # source still exists

        self._client.artifacts.move(copy_path, move_path, dryrun=True)
        self._client.artifacts.info(copy_path)  # dry run must not move

        moved = self._client.artifacts.move(copy_path, move_path)
        self.assertEqual(moved.path, "/" + move_path.split("/", 1)[1])
        with self.assertRaises(ArtifactNotFoundError):
            self._client.artifacts.info(copy_path)

        self._client.artifacts.info(move_path) # moved file must exist now

        with self.assertRaises(ArtifactNotFoundError):
            self._client.artifacts.copy(f"{folder}/does-not-exist.txt", copy_path)

    @pytest.mark.order(13)
    def test_10_deploy_by_checksum(self) -> None:
        self.logger.info("start test deploy_by_checksum")
        content = b"deploy by checksum test\n"
        artifact_path = self._deploy_test_file("checksum.txt", content)
        folder = artifact_path.rsplit("/", 1)[0]

        with tempfile.TemporaryDirectory() as tmp_dir:
            same_content = Path(tmp_dir) / "same.txt"
            same_content.write_bytes(content)
            info = self._client.artifacts.deploy(same_content, f"{folder}/checksum_copy.txt", checksum_enabled=True)
            self.assertEqual(info.size, len(content))

            unknown_content = Path(tmp_dir) / "unknown.txt"
            unknown_content.write_bytes(f"unknown content {tmp_dir}\n".encode())
            with self.assertRaises(ArtifactNotFoundError):
                self._client.artifacts.deploy(unknown_content, f"{folder}/unknown.txt", checksum_enabled=True)

    @pytest.mark.order(14)
    def test_11_deploy_and_download_folder(self) -> None:
        self.logger.info("start test deploy_and_download_folder")
        folder = f"{self.TEST_ROOT}/{self._testMethodName}"
        self.addCleanup(self._cleanup_folder, folder)
        files = {"a.txt": b"a\n", "sub/b.txt": b"b\n", "sub/deeper/c.txt": b"c\n"}

        with tempfile.TemporaryDirectory() as upload_dir, tempfile.TemporaryDirectory() as download_dir:
            local_root = Path(upload_dir) / "tree"
            for name, content in files.items():
                (local_root / name).parent.mkdir(parents=True, exist_ok=True)
                (local_root / name).write_bytes(content)
            self._client.artifacts.deploy(local_root, f"{folder}/tree")

            listed = self._client.artifacts.list(f"{folder}/tree", recursive=True, list_folders=False)
            self.assertCountEqual([f.uri for f in listed.files], [f"/{name}" for name in files])

            local_tree = self._client.artifacts.download(f"{folder}/tree", download_dir)
            self.assertEqual(local_tree, Path(download_dir) / "tree")
            for name, content in files.items():
                self.assertEqual((local_tree / name).read_bytes(), content, f"content of {name} differs")

    @pytest.mark.order(15)
    def test_12_stream(self) -> None:
        self.logger.info("start test stream")
        content = b"stream test\n" * 2000
        artifact_path = self._deploy_test_file("stream.txt", content)
        self.assertEqual(b"".join(self._client.artifacts.stream(artifact_path, chunk_size=1024)), content)
        with self.assertRaises(ArtifactNotFoundError):
            self._client.artifacts.stream(f"{self.TEST_ROOT}/does/not/exist.txt")

    @pytest.mark.order(16)
    def test_13_property_values_with_special_characters(self) -> None:
        """
        Property values may contain the separator characters of the properties parameter (";", "=", ",", "|")
        and backslashes. They must be stored unchanged by set_properties, update_properties and deploy.
        """
        self.logger.info("start test property_values_with_special_characters")
        special = {
            "semicolon": ["a;b"],
            "equals": ["a=b"],
            "comma": ["a,b"],
            "pipe": ["a|b"],
            "backslash": ["a\\b"],
            "multi": ["x;y", "z=1"],
            "plain": ["v1", "v2"],
        }

        def assert_stored(stored: dict[str, list[str]], method: str) -> None:
            for key, values in special.items():
                self.assertCountEqual(stored.get(key, []), values, f"{method}: values of {key!r} differ")
            unexpected = set(stored) - set(special)
            self.assertFalse(unexpected, f"{method}: values were split into additional properties {unexpected}")

        # deploy with matrix parameters
        deployed = self._deploy_test_file("deploy_special.txt", b"special characters\n", properties=special)
        assert_stored(self._client.artifacts.properties(deployed).properties, "deploy")

        folder = deployed.rsplit("/", 1)[0]
        with tempfile.TemporaryDirectory() as tmp_dir:
            local_file = Path(tmp_dir) / "plain.txt"
            local_file.write_bytes(b"no properties\n")
            for method in ("set_properties", "update_properties"):
                artifact_path = f"{folder}/{method}.txt"
                self._client.artifacts.deploy(local_file, artifact_path)
                result = getattr(self._client.artifacts, method)(artifact_path, special)
                assert_stored(result.properties, method)
