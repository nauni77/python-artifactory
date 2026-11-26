from __future__ import annotations

import logging
import urllib.parse
from typing import List

import requests

from pyartifactory.enums import ServiceType
from pyartifactory.exception import UserAlreadyExistsError, UserNotFoundError, handle_exception
from pyartifactory.models.user import NewUser, SimpleUser, UserDetails
from pyartifactory.objects.object import ArtifactoryObject

logger = logging.getLogger("pyartifactory")


class ArtifactoryUser(ArtifactoryObject):
    """
    Manipulate an artifactory user
    API details: https://docs.jfrog.com/administration/reference/getuserdetails

    Mabe useful will be:
    - Add or remove users from groups:
      https://docs.jfrog.com/administration/reference/updateusergroups
    - Change a user password
      https://docs.jfrog.com/administration/reference/changeuserpassword
    """
    _uri_v2 = "access/api/v2/users"

    def _user_uri(self, username: str) -> str:
        """URI of a single user, the username is URL encoded (e.g. users from LDAP/SAML with special characters)."""
        return f"{self._uri_v2}/{urllib.parse.quote(username, safe='')}"

    def create(self, user: NewUser) -> UserDetails:
        """
        Create user
        API details: https://docs.jfrog.com/administration/reference/createuser

        :param user: NewUser object
        :return: User
        """
        username = user.username

        try:
            self.get(username)
        except UserNotFoundError:
            # This should happen, because the user should not exist yet.
            # We can proceed to create the user. Executing the creation of the user at except block
            # will cause to hide the reason of the failure if the creation fails.
            # So we just pass here and continue to create the user.
            pass
        else:
            raise UserAlreadyExistsError(f"User {username} already exists")

        data = user.model_dump(exclude_none=True)
        data["password"] = user.password.get_secret_value()
        headers = {
            "accept": "application/json",
            "content-type": "application/json",
        }

        try:
            self._post(f"{self._uri_v2}", headers=headers, json=data)
        except requests.exceptions.HTTPError as error:
            handle_exception(error, f"User {username} creation failed", ServiceType.USERS)

        logger.debug("User %s successfully created", username)
        return self.get(username)


    def get(self, name: str) -> UserDetails:
        """
        Read user from artifactory. Fill object if existed.
        API: https://docs.jfrog.com/administration/reference/getuserdetails

        :param name: Name of the user to retrieve
        :return: UserModel
        """
        try:
            response = self._get(self._user_uri(name))
            logger.debug("User %s found", name)
            return UserDetails(**response.json())
        except requests.exceptions.HTTPError as error:
            handle_exception(error, f"User {name} retrieval failed", ServiceType.USERS)

    def list(self, page_size: int | None = None) -> List[SimpleUser]:
        """
        Lists all the users
        API: https://docs.jfrog.com/administration/reference/getuserlist

        The API is paginated: each response contains a "cursor" pointing to the next page.
        All pages are fetched, so the result always contains all users.

        :param page_size: Number of users per request ("limit"), None uses the default of Artifactory
        :return: UserList
        """
        users: List[SimpleUser] = []
        seen_cursors: set[str] = set()
        cursor: str | None = None
        while True:
            params: dict[str, object] = {}
            if page_size is not None:
                params["limit"] = page_size
            if cursor is not None:
                params["cursor"] = cursor
            try:
                response = self._get(route=self._uri_v2, headers={"accept": "application/json"}, params=params)
            except requests.exceptions.HTTPError as error:
                handle_exception(error, "List users failed", ServiceType.USERS)
            body = response.json()
            page = body.get("users", [])
            users.extend(SimpleUser(**user) for user in page)
            cursor = body.get("cursor")
            # the last page has no cursor; also stop on an empty page or a repeated cursor to never loop endlessly
            if not cursor or not page or cursor in seen_cursors:
                break
            seen_cursors.add(cursor)
        logger.debug("List all users successful, found %d users", len(users))
        return users

    def update_partial(self, username: str, data: dict[str, object]) -> UserDetails:
        """
        Updates an artifactory user
        API: https://docs.jfrog.com/administration/reference/updateuser

        All fields are optional;
        if a specific field is not specified the value will not change.
        Only put the data you want to change in the request body.

        Attention: Groups are not supported during this update!

        During an update the password only needs to be provided,
        if the 'internal_password_disabled' changes from True to False.

        :param username: username of the user to update
        :param data: Dictionary of values to update
        :return: UserDetails
        """
        # check if user exists, if not raise UserNotFoundError
        self.get(username)

        # define application/json for the request
        headers = {
            "accept": "application/json",
            "content-type": "application/json",
        }

        # only log the changed keys, never the values: they may contain a password
        logger.info("update existing user %s, changed fields: %s", username, [getattr(key, "value", key) for key in data])

        try:
            self._patch(
                self._user_uri(username),
                headers=headers,
                json=data,
            )
        except requests.exceptions.HTTPError as error:
            handle_exception(error, f"User {username} update failed", ServiceType.USERS)

        logger.debug("User %s successfully updated", username)
        return self.get(username)

    def update(self, username: str, data: UserDetails) -> UserDetails:
        """
        This works only with Artifactory 7.128.0 and newer.
        Use as update_partial, but with a UserDetails object instead of a dictionary.
        API: https://docs.jfrog.com/administration/reference/updateuser

        :param username: username of the user to update
        :param data: User object
        :raises ValueError: if data is None
        :return: UserDetails
        """
        if data is None:
            raise ValueError("data must not be None")
        values = data.model_dump(exclude_none=True, exclude={"last_logged_in", "groups", "status", "realm"})
        return self.update_partial(username, values)

    def delete(self, username: str) -> None:
        """
        Delete user
        API: https://docs.jfrog.com/administration/reference/deleteuser

        :param username: Name of the user to delete
        :return: None
        """
        try:
            self._delete(self._user_uri(username))
        except requests.exceptions.HTTPError as error:
            handle_exception(error, f"User {username} deletion failed", ServiceType.USERS)
        logger.debug("User %s successfully deleted", username)

    def unlock(self, name: str) -> None:
        """
        Unlock user
        API: https://docs.jfrog.com/administration/reference/unlockuser

        Artifactory answers 404 for a missing user and for a user which is not locked.
        To distinguish both, the existence of the user is checked first.
        Unlocking a user which is not locked is not an error, nothing needs to be done.

        :param name: Name of the user to unlock
        :raises UserNotFoundError: if the user does not exist
        :return none
        """
        # raises UserNotFoundError if the user does not exist
        self.get(name)
        try:
            self._post(f"{self._user_uri(name)}/unlock")
        except requests.exceptions.HTTPError as error:
            if error.response is not None and error.response.status_code == 404:
                logger.info("User %s is not locked, nothing to unlock", name)
                return
            handle_exception(error, f"User {name} unlock failed", ServiceType.USERS)
        logger.debug("User %s successfully unlocked", name)
