from __future__ import annotations

import logging
import os
import urllib
from collections.abc import Iterator
from pathlib import Path
from typing import Dict, List, Optional, Union

import requests
from pydantic import ValidationError
from requests import Response

from pyartifactory.exception import (ArtifactNotFoundError,
                                     BadPropertiesError, PropertyNotFoundError,
                                     handle_exception)
from pyartifactory.models.artifact import (
    ArtifactFileInfoResponse,
    ArtifactFolderInfoResponse,
    ArtifactInfoResponse,
    ArtifactListResponse,
    ArtifactPropertiesResponse,
    ArtifactStatsResponse,
    Checksums,
)
from pyartifactory.enums import ServiceType
from pyartifactory.objects.object import ArtifactoryObject

logger = logging.getLogger("pyartifactory")


class ArtifactoryArtifact(ArtifactoryObject):
    """
    Models an artifactory artifact access.
    """

    @staticmethod
    def _get_path_prefix(artifact_path: str):
        if artifact_path.startswith("/"):
            artifact_path = artifact_path[1:]
        return artifact_path.rsplit("/", 1)[0] + "/" if "/" in artifact_path else ""

    @staticmethod
    def _remove_prefix(_str: str, prefix: str) -> str:
        if _str.startswith(prefix):
            return _str[len(prefix):]
        raise ValueError(f"Input string, '{_str}', doesn't have the prefix: '{prefix}'")

    def _walk(self, artifact_path: str, topdown: bool = True) -> Iterator[ArtifactInfoResponse]:
        """Iterate over artifact (file or directory) recursively.

        :param artifact_path: Path to file or folder in Artifactory
        :param topdown: True for a top-down (directory first) traversal
        """
        info = self.info(artifact_path)
        if not isinstance(info, ArtifactFolderInfoResponse):
            yield info
        else:
            if topdown:
                yield info
            for subdir in (child for child in info.children if child.folder is True):
                yield from self._walk(artifact_path + subdir.uri, topdown=topdown)
            for file in (child for child in info.children if child.folder is not True):
                yield from self._walk(artifact_path + file.uri, topdown=topdown)
            if not topdown:
                yield info

    def info(self,
             artifact_path: Path | str) -> ArtifactInfoResponse:
        """
        Retrieve information about a file or a folder

        See https://www.jfrog.com/confluence/display/JFROG/Artifactory+REST+API#ArtifactoryRESTAPI-FolderInfo
        and https://www.jfrog.com/confluence/display/JFROG/Artifactory+REST+API#ArtifactoryRESTAPI-FileInfo

        :param artifact_path: Path to file or folder in Artifactory
        """
        if isinstance(artifact_path, str):
            artifact_path = Path(artifact_path.lstrip("/"))

        try:
            artifact_as_posix = artifact_path.as_posix()
            artifact_as_url = urllib.parse.quote(artifact_as_posix)
            response = self._get(f"artifactory/api/storage/{artifact_as_url}")
            try:
                artifact_info: ArtifactInfoResponse = ArtifactFolderInfoResponse.model_validate(response.json())
            except ValidationError:
                artifact_info = ArtifactFileInfoResponse.model_validate(response.json())
            return artifact_info
        except requests.exceptions.HTTPError as error:
            handle_exception(error, str(artifact_path), ServiceType.ARTIFACTS)


    def deploy(self,
               local_file_location: Path | str,
               artifact_path: Path | str,
               properties: Dict[str, List[str]] | None = None,
               checksum_enabled: bool = False) -> ArtifactInfoResponse:
        """
        API:
        - Deploy Artifact or Create Directory
          https://docs.jfrog.com/artifactory/reference/deployartifact
        - Deploy Artifact by Checksum, if checksum already exists it will just be delivered but not uploaded
          https://docs.jfrog.com/artifactory/reference/deployartifactbychecksum
        - Deploy Artifacts from Archive, zip, tar, tar.gz. tgz is supported, only the extracted files will be deployed, not the archive itself
          https://docs.jfrog.com/artifactory/reference/deployartifactsfromarchive

        Deploy a file or directory.
        :param local_file_location: Location of the file or folder to deploy
        :param artifact_path: Path to artifactory in Artifactory
        :param properties: Properties to set on the artifact
        :param checksum_enabled: Enable checksum generation and use it for validation of the deployment.
                                 This does not upload the file if the checksum already exists in Artifactory.
                                 This is useful for large files that are already present in Artifactory.
                                 It fails, if the checksum does not exist in Artifactory,
                                 so it is not a replacement for a normal deploy.
        """

        local_file = Path(local_file_location)
        # don't use prefix because of recursion in case of directories
        artifact_folder = Path(artifact_path)

        if local_file.is_dir():
            for root, _, files in os.walk(local_file.as_posix()):
                new_root = f"{artifact_folder}/{root[len(local_file.as_posix()) :]}"
                for file in files:
                    self.deploy(Path(f"{root}/{file}"), Path(f"{new_root}/{file}"), properties, checksum_enabled)
        else:
            # add prefix to upload path, not used for recursion!
            artifact_folder = Path("artifactory", artifact_path)
            properties_param_str = ""
            if properties is not None:
                # matrix parameters: one key=value pair per value. Artifactory does not unescape backslashes here,
                # so the values are percent-encoded instead (";" would otherwise start a new property)
                properties_param_str = ";".join(f"{k}={urllib.parse.quote(value, safe='')}"
                                                for k, values in properties.items() for value in values)
            route = ";".join(s for s in [artifact_folder.as_posix(), properties_param_str] if s)
            artifact_check_sums = Checksums.generate(local_file)
            headers = {
                "X-Checksum-Sha1": artifact_check_sums.sha1,
                "X-Checksum-Sha256": artifact_check_sums.sha256,
                "X-Checksum": artifact_check_sums.md5,
            }
            if checksum_enabled:
                headers["X-Checksum-Deploy"] = "true"
                try:
                    self._put(
                        route=route,
                        headers=headers,
                    )
                except requests.exceptions.HTTPError as error:
                    if error.response.status_code == 404:
                        message = (
                            f"Artifact {artifact_path} does not exist in Artifactory,"
                            f" content is expected to deploy by checksum"
                        )
                        logger.error(message)
                        raise ArtifactNotFoundError(message)
                    handle_exception(error, str(artifact_path), ServiceType.ARTIFACTS)
            else:
                headers["X-Checksum-Deploy"] = "false"
                with local_file.open("rb") as stream:
                    self._put(route=route, headers=headers, data=stream)

            logger.debug("Artifact %s successfully deployed", local_file)

        return self.info(artifact_path)



    def _download(self,
                  artifact_path: str,
                  local_directory_path: Optional[Path] = None) -> Path:
        """
        Download artifact (file) into local directory.
        :param artifact_path: Path to file in Artifactory
        :param local_directory_path: Local path to where the artifact will be downloaded
        :return: File name
        """
        local_filename = artifact_path.split("/")[-1]

        if local_directory_path:
            local_directory_path.mkdir(parents=True, exist_ok=True)
            local_file_full_path = local_directory_path / local_filename
        else:
            local_file_full_path = Path(local_filename)

        # open the stream first, so that no empty file is created if the artifact does not exist
        chunks = self.stream(artifact_path)
        with local_file_full_path.open("wb") as file:
            for chunk in chunks:
                file.write(chunk)
        logger.debug("Artifact %s successfully downloaded", local_filename)
        return local_file_full_path

    def stream(self,
               artifact_path: str,
               chunk_size: int = 8192) -> Iterator[bytes]:
        """
        Open an Iterator stream of an artifact (file).
        :param artifact_path: Path to file in Artifactory
        :param chunk_size: Size of bytes in a chunk
        :return: Iterator of byte chunks
        """
        artifact_path = artifact_path.lstrip("/")

        artifact_path_url = urllib.parse.quote(artifact_path)
        try:
            response = self._get(f"artifactory/{artifact_path_url}", stream=True)
        except requests.exceptions.HTTPError as error:
            handle_exception(error, f"Artifact path: {artifact_path}", ServiceType.ARTIFACTS)
        # Filter out keep-alive new chunks with a filter function
        return filter(
            lambda chunk: chunk,
            response.iter_content(chunk_size=chunk_size),
        )

    def retrieve(self,
                 repo_key: str,
                 file_path: str,
                 local_directory_path: Path | str = ".",
                 chunk_size: int = 8192) -> Path:
        """
        Retrieve Artifact: download an artifact (file) into a local directory.
        API: https://docs.jfrog.com/artifactory/reference/retrieveartifact
             GET /artifactory/{repoKey}/{filePath}

        Further interesting APIs (not implemented yet):
        - retrieve folder or repository archive
          https://docs.jfrog.com/artifactory/reference/retrievefolderorrepositoryarchive
        - artifacts sync download (to trigger caching on remote repositories)
          -> download without downloading the file to the client. Just show the download progress.
          https://docs.jfrog.com/artifactory/reference/artifactsyncdownload

        :param repo_key: Key of the repository, e.g. "test-generic"
        :param file_path: Path to the file inside the repository, e.g. "folder/file.txt"
        :param local_directory_path: Local directory where the file will be stored, default "."
        :param chunk_size: Size of bytes in a chunk while streaming the content
        :return: Path of the downloaded local file
        :raises ArtifactNotFoundError: if the artifact does not exist
        """
        repo_key = repo_key.strip("/")
        file_path = file_path.strip("/")
        if not repo_key or not file_path:
            raise ValueError("repo_key and file_path must not be empty")

        artifact_path = f"{repo_key}/{file_path}"
        route = f"artifactory/{urllib.parse.quote(artifact_path)}"

        local_directory = Path(local_directory_path)
        local_directory.mkdir(parents=True, exist_ok=True)
        local_file = local_directory / file_path.split("/")[-1]

        try:
            with self._get(route, stream=True) as response, local_file.open("wb") as file:
                for chunk in response.iter_content(chunk_size=chunk_size):
                    if chunk:  # filter out keep-alive chunks
                        file.write(chunk)
        except requests.exceptions.HTTPError as error:
            handle_exception(error, f"Artifact path: {artifact_path}", ServiceType.ARTIFACTS)
        except Exception:
            # do not leave a partially written file behind
            local_file.unlink(missing_ok=True)
            raise

        logger.debug("Artifact %s successfully retrieved to %s", artifact_path, local_file)
        return local_file

    def download(self,
                 artifact_path: str,
                 local_directory_path: str = ".") -> Path:
        """
        Download an artifact (file or directory) into local directory.
        Directories are walked recursively via the storage API, files are retrieved one by one.

        :param artifact_path: Path to file or directory in Artifactory, includes the repository name
        :param local_directory_path: Local path to where the artifact will be downloaded, default "."
        :return: name of the created file or directory stored all files from the artifact_path
        """
        artifact_path = artifact_path.rstrip("/")
        basename = artifact_path.split("/")[-1]
        prefix = self._get_path_prefix(artifact_path)
        for art in self._walk(artifact_path):
            full_path = art.repo + art.path
            local_artifact_path = self._remove_prefix(full_path, prefix)
            local_path = Path(local_directory_path) / local_artifact_path
            if isinstance(art, ArtifactFolderInfoResponse):
                local_path.mkdir(exist_ok=True)
            else:
                logger.debug(f"Start downloading artifact {full_path} to {local_path}")
                self._download(full_path, local_path.parent)
        return Path(local_directory_path).joinpath(basename)


    def list(self,
             artifact_path: str,
             recursive: bool = True,
             depth: int | None = None,
             list_folders: bool = True) -> ArtifactListResponse:
        """
        Get Storage Item Information
        Retrieve a list of files or a folders
        API: https://docs.jfrog.com/artifactory/reference/getstorageitem

        :param artifact_path: Path to _folder_ in Artifactory
        :param recursive: Recursively retrieve files and folders
        :param depth: The depth to recursively retrieve
        :param list_folders: True, include folders in the response; False, only include files in the response
        :return: A list of artifacts in Artifactory
        """
        try:
            params = {
                "deep": int(recursive),
                "listFolders": int(list_folders),
            }
            if depth is not None:
                params.update(depth=depth)
            response = self._get(f"artifactory/api/storage/{artifact_path}?list", params=params)
            artifact_list: ArtifactListResponse = ArtifactListResponse.model_validate(response.json())
            return artifact_list
        except requests.exceptions.HTTPError as error:
            http_response: Union[Response, None] = error.response
            if isinstance(http_response, Response) and http_response.status_code == 404:
                logger.error("Artifact %s does not exist", artifact_path)
                raise ArtifactNotFoundError(f"Artifact {artifact_path} does not exist")
            handle_exception(error, f"Artifact path: {artifact_path}", ServiceType.ARTIFACTS)

    # characters with a special meaning in the "properties" parameter: ";" separates properties,
    # "=" separates key and value, "," and "|" separate multiple values.
    # A backslash itself is NOT escaped: Artifactory does not unescape "\\", it would store two backslashes.
    _PROPERTY_SPECIAL_CHARS = (",", "|", ";", "=")

    @classmethod
    def _escape_property_value(cls,
                               value: str) -> str:
        """
        Escape the special characters of a property value with a backslash.
        Used for the "properties" query parameter of set_properties.
        Not usable for the matrix parameters of deploy, there Artifactory does not unescape, see deploy().
        """
        for char in cls._PROPERTY_SPECIAL_CHARS:
            value = value.replace(char, f"\\{char}")
        return value

    def _format_properties(self,
                           properties: Dict[str, List[str]]) -> str:
        """
        Format properties for the "properties" parameter: key1=v1,v2;key2=v3
        Values are escaped, keys not, because Artifactory rejects keys with special characters anyway.
        """
        return ";".join(
            f"{key}={','.join(self._escape_property_value(value) for value in values)}"
            for key, values in properties.items()
        )

    def properties(self,
                   artifact_path: str,
                   properties: Optional[List[str]] = None) -> ArtifactPropertiesResponse:
        """
        API: https://docs.jfrog.com/artifactory/reference/getitemproperties

        :param artifact_path: Path to file or folder in Artifactory
        :param properties: List of properties to retrieve, all properties if empty
        :return: Artifact properties
        :raises ArtifactNotFoundError: if the artifact does not exist
        :raises PropertyNotFoundError: if the artifact exists but none of the requested properties is set
        """
        if properties is None:
            properties = []
        artifact_path = artifact_path.lstrip("/")
        try:
            response = self._get(
                f"artifactory/api/storage/{urllib.parse.quote(artifact_path)}",
                params={"properties": ",".join(properties)},
            )
            logger.debug("Artifact Properties successfully retrieved")
            return ArtifactPropertiesResponse(**response.json())
        except requests.exceptions.HTTPError as error:
            http_response: Union[Response, None] = error.response
            if isinstance(http_response, Response) and http_response.status_code == 404:
                # Artifactory answers 404 for a missing artifact and for missing properties as well,
                # info() raises ArtifactNotFoundError if the artifact itself does not exist
                self.info(artifact_path)
                raise PropertyNotFoundError(
                    f"Properties {properties} were not found on artifact {artifact_path}") from error
            handle_exception(error, f"Artifact path: {artifact_path}", ServiceType.ARTIFACTS)

    def set_properties(
        self,
        artifact_path: str,
        properties: Dict[str, List[str]],
        recursive: bool = True,
    ) -> ArtifactPropertiesResponse:
        """
        :param artifact_path: Path to file or folder in Artifactory
        :param properties: List of properties to update
        :param recursive: If set to true, properties will be applied recursively to subfolders and files
        :return: None
        """
        if properties is None:
            properties = {}
        artifact_path = artifact_path.lstrip("/")
        properties_param_str = self._format_properties(properties)
        try:
            self._put(
                f"artifactory/api/storage/{artifact_path}",
                params={
                    "recursive": int(recursive),
                    "properties": properties_param_str,
                },
            )
            logger.debug("Artifact Properties successfully set")
            return self.properties(artifact_path)
        except requests.exceptions.HTTPError as error:
            http_response: Union[Response, None] = error.response
            if isinstance(http_response, Response) and http_response.status_code == 400:
                logger.error("A property value includes forbidden special characters")
                raise BadPropertiesError("A property value includes forbidden special characters")
            elif isinstance(http_response, Response) and http_response.status_code == 404:
                logger.error("Artifact %s does not exist", artifact_path)
                raise ArtifactNotFoundError(f"Artifact {artifact_path} does not exist")
            handle_exception(error, f"Artifact path: {artifact_path}", ServiceType.ARTIFACTS)

    def update_properties(
        self,
        artifact_path: str,
        properties: Dict[str, List[str]],
        recursive: bool = True,
    ) -> ArtifactPropertiesResponse:
        """
        :param artifact_path: Path to file or folder in Artifactory
        :param properties: List of properties to update
        :param recursive: If set to true, properties will be applied recursively to subfolders and files
        :return: None
        """
        if properties is None:
            properties = {}
        artifact_path = artifact_path.lstrip("/")
        try:
            self._patch(
                f"artifactory/api/metadata/{artifact_path}",
                params={"recursiveProperties": int(recursive)},
                headers={"Content-Type": "application/json"},
                json={"props": properties},
            )
            logger.debug("Artifact Properties successfully updated")
            return self.properties(artifact_path)
        except requests.exceptions.HTTPError as error:
            http_response: Union[Response, None] = error.response
            if isinstance(http_response, Response) and http_response.status_code == 400:
                logger.error("Error updating artifact properties")
                raise BadPropertiesError("Error updating artifact properties")
            handle_exception(error, f"Error updating artifact properties", ServiceType.ARTIFACTS)

    def stats(self,
              artifact_path: str) -> ArtifactStatsResponse:
        """
        API: https://docs.jfrog.com/artifactory/reference/filestatistics

        :param artifact_path: Path to file in Artifactory
        :return: Artifact Stats
        :raises ArtifactNotFoundError: if the artifact does not exist
        """
        artifact_path = artifact_path.lstrip("/")
        try:
            response = self._get(f"artifactory/api/storage/{urllib.parse.quote(artifact_path)}?stats")
        except requests.exceptions.HTTPError as error:
            handle_exception(error, f"Artifact path: {artifact_path}", ServiceType.ARTIFACTS)
        logger.debug("Artifact stats successfully retrieved")
        return ArtifactStatsResponse(**response.json())

    def copy(self,
             artifact_current_path: str,
             artifact_new_path: str,
             dryrun: bool = False) -> ArtifactInfoResponse:
        """
        API: https://docs.jfrog.com/artifactory/reference/copyitem

        :param artifact_current_path: Current path to file
        :param artifact_new_path: New path to file
        :param dryrun: Dry run
        :return: ArtifactInfoResponse: info of the copied artifact, on dry run the info of the source artifact
        """
        return self._copy_or_move("copy", artifact_current_path, artifact_new_path, dryrun)

    def _copy_or_move(self,
                      operation: str,
                      artifact_current_path: str,
                      artifact_new_path: str,
                      dryrun: bool) -> ArtifactInfoResponse:
        """
        Inner call for copy and move, both APIs have the same signature.

        :param operation: "copy" or "move"
        :return: info of the target artifact, on dry run the info of the (unchanged) source artifact
        """
        artifact_current_path = artifact_current_path.lstrip("/")
        artifact_new_path = artifact_new_path.lstrip("/")
        try:
            self._post(f"artifactory/api/{operation}/{urllib.parse.quote(artifact_current_path)}",
                       params={"to": f"/{artifact_new_path}", "dry": int(dryrun)})
        except requests.exceptions.HTTPError as error:
            handle_exception(error, f"Artifact path: {artifact_current_path}", ServiceType.ARTIFACTS)
        if dryrun:
            # nothing was changed, the target does not exist
            logger.debug("Artifact %s: %s dry run successful", artifact_current_path, operation)
            return self.info(artifact_current_path)
        logger.debug("Artifact %s: %s to %s successful", artifact_current_path, operation, artifact_new_path)
        return self.info(artifact_new_path)

    def move(self,
             artifact_current_path: str,
             artifact_new_path: str,
             dryrun: bool = False) -> ArtifactInfoResponse:
        """
        API: https://docs.jfrog.com/artifactory/reference/moveitem

        :param artifact_current_path: Current path to file
        :param artifact_new_path: New path to file
        :param dryrun: Dry run
        :return: ArtifactInfoResponse: info of the moved artifact, on dry run the info of the source artifact
        """
        return self._copy_or_move("move", artifact_current_path, artifact_new_path, dryrun)

    def delete(self,
               artifact_path: str) -> None:
        """
        API: https://docs.jfrog.com/artifactory/reference/deleteitem

        :param artifact_path: Path to file in Artifactory
        """
        artifact_path = artifact_path.lstrip("/")
        try:
            self._delete(f"artifactory/{urllib.parse.quote(artifact_path)}")
        except requests.exceptions.HTTPError as error:
            handle_exception(error, f"Artifact path: {artifact_path}", ServiceType.ARTIFACTS)
        logger.debug("Artifact %s successfully deleted", artifact_path)
