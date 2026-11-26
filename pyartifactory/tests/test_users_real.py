from __future__ import annotations

import unittest

import pytest
from pydantic import EmailStr, SecretStr

from pyartifactory import Artifactory
from pyartifactory.exception import BadRequestError, UserAlreadyExistsError, UserNotFoundError
from pyartifactory.models import SimpleUser, NewUser, UserDetails
from pyartifactory.models.user import UserUpdateParamKeysEnum
from pyartifactory.tests.base_test_real import TestBaseReal
from pyartifactory.tests.data.data import TestData

import logging

class TestUsersReal(TestBaseReal):

    NOT_EXISTING_USERNAME = "not_existing_user_1234567890"

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.logger.info("setting up the test class for TestSystemBaseReal")
        cls.logger = logging.getLogger("pyartifactory_users_real")
        cls._TEST_USER = TestData.TEST_USERS[0]

    def _delete_test_user(self) -> None:
        """
        Deletes the first test user, so every test starts with a fresh user.
        """
        client: Artifactory = TestUsersReal.CLIENT_DEFAULT
        username: str = TestUsersReal._TEST_USER.username
        try:
            client.users.delete(username)
            self.logger.info(f"user {username} - deleted existing user")
        except UserNotFoundError:
            pass

    def _create_test_user(self) -> str:
        """
        (Re-)creates the first test user, so every test starts with a fresh user.
        :return: username of the test user
        """
        client: Artifactory = TestUsersReal.CLIENT_DEFAULT
        username: str = TestUsersReal._TEST_USER.username

        self._delete_test_user()

        client.users.create(NewUser(username=username,
                                    password=SecretStr(TestUsersReal._TEST_USER.password),
                                    email=TestUsersReal._TEST_USER.email,
                                    admin=False))
        return username

    def setUp(self):
        super().setUp()
        self.logger.info(f"setting up the test case for TestSystemBaseReal.{self._testMethodName}")
        self._delete_test_user()

    @pytest.mark.order(1)
    def test_01_get_user_list(self) -> None:
        """
        This works on new artifactory and at the old API
        """
        user_list: list[SimpleUser] = self.CLIENT_DEFAULT.users.list()
        self.assertGreater(len(user_list), 0, "user list is empty")
        self.logger.info(f"number of found users in list: {len(user_list)}")

        found: bool = False
        for cur in user_list:
            if cur.username.lower() == TestUsersReal._TEST_USER.username:
                self.logger.info(f"found '{TestUsersReal._TEST_USER.username}' in user list: {cur}")
                found = True

        self.assertEqual(found, False, "user should not exist yet in user list")
        self._create_test_user()
        user_list: list[SimpleUser] = self.CLIENT_DEFAULT.users.list()
        for cur in user_list:
            if cur.username.lower() == TestUsersReal._TEST_USER.username:
                self.logger.info(f"found '{TestUsersReal._TEST_USER.username}' in user list: {cur}")
                found = True
        self.assertTrue(found, f"did not find '{TestUsersReal._TEST_USER.username}' in user list, but it should exist now")

    @pytest.mark.order(2)
    def test_02_get_user_list_paginated(self) -> None:
        """
        The user list API is paginated with a cursor. With a small page size the list needs several requests
        and must return exactly the same users as with the default page size.
        """
        client: Artifactory = TestUsersReal.CLIENT_DEFAULT
        all_users = [user.username for user in client.users.list()]
        page_size = 3
        self.assertGreater(len(all_users), page_size, "need more users than one page to test the pagination")

        paginated_users = [user.username for user in client.users.list(page_size=page_size)]
        self.assertEqual(len(paginated_users), len(set(paginated_users)), "users must not be returned twice")
        self.assertCountEqual(paginated_users, all_users, "paginated list differs from the full list")

    @pytest.mark.order(10)
    def test_10_get_user_detail(self):
        # anonymous should always exist in Artifactory, so we can use it for testing
        user_detail: UserDetails = self.CLIENT_DEFAULT.users.get("anonymous")
        self.assertIsNotNone(user_detail)
        self.assertEqual(user_detail.username, "anonymous")

    @pytest.mark.order(11)
    def test_11_get_not_existing_user(self):
        with self.assertRaises(UserNotFoundError):
            self.CLIENT_DEFAULT.users.get(self.NOT_EXISTING_USERNAME)

    @pytest.mark.order(20)
    def test_20_delete_create_local_user(self) -> None:
        client: Artifactory = TestUsersReal.CLIENT_DEFAULT
        new_user: NewUser = NewUser(
            username=TestUsersReal._TEST_USER.username,
            password=SecretStr(TestUsersReal._TEST_USER.password),
            email=TestUsersReal._TEST_USER.email)

        username = new_user.username

        # should not exist yet, because setUp() deletes the test user
        with self.assertRaises(UserNotFoundError):
            client.users.get(username)

        self.logger.info(f"add user {username}")
        client.users.create(new_user)
        self.logger.info(f"add user {username} - DONE!")

        created: UserDetails = client.users.get(username)
        self.assertEqual(created.username, username)
        self.assertEqual(created.email, TestUsersReal._TEST_USER.email)

        # creating the same user again must fail
        with self.assertRaises(UserAlreadyExistsError):
            client.users.create(new_user)

        # delete the user and check it is gone
        client.users.delete(username)
        with self.assertRaises(UserNotFoundError):
            client.users.get(username)
        self.assertNotIn(username, [user.username for user in client.users.list()])

    @pytest.mark.order(21)
    def test_21_delete_not_existing_user(self) -> None:
        with self.assertRaises(UserNotFoundError):
            TestUsersReal.CLIENT_DEFAULT.users.delete(self.NOT_EXISTING_USERNAME)

    @pytest.mark.order(22)
    def test_22_user_with_special_characters(self) -> None:
        """
        Usernames from LDAP/SAML often look like an email address. The username is part of the URL,
        so it must be URL encoded for get, update, unlock and delete.
        """
        client: Artifactory = TestUsersReal.CLIENT_DEFAULT
        username = f"{TestUsersReal._TEST_USER.username}.special@company.de"

        def cleanup() -> None:
            try:
                client.users.delete(username)
            except UserNotFoundError:
                pass

        cleanup()
        self.addCleanup(cleanup)

        created: UserDetails = client.users.create(NewUser(username=username,
                                                           password=SecretStr(TestUsersReal._TEST_USER.password),
                                                           email=TestUsersReal._TEST_USER.email))
        self.assertEqual(created.username, username)
        self.assertEqual(client.users.get(username).username, username)
        self.assertIn(username, [user.username for user in client.users.list()])

        changed_email = "special.changed@company.de"
        self.assertEqual(client.users.update_partial(username, {UserUpdateParamKeysEnum.email: changed_email}).email,
                         changed_email)
        client.users.unlock(username)

        client.users.delete(username)
        with self.assertRaises(UserNotFoundError):
            client.users.get(username)

    @pytest.mark.order(23)
    def test_23_create_user_with_invalid_password(self) -> None:
        """
        Artifactory rejects a password which does not match the password policy with 400 Bad Request.
        This must not be reported as UserNotFoundError.
        """
        client: Artifactory = TestUsersReal.CLIENT_DEFAULT
        username = TestUsersReal._TEST_USER.username
        with self.assertRaises(BadRequestError):
            client.users.create(NewUser(username=username, password=SecretStr("a"), email=TestUsersReal._TEST_USER.email))
        with self.assertRaises(UserNotFoundError):
            client.users.get(username)

    @pytest.mark.order(30)
    def test_30_update_local_user(self) -> None:
        """
        update_partial works with a dictionary, update with a UserDetails object (Artifactory 7.128.0 and newer).
        """
        client: Artifactory = TestUsersReal.CLIENT_DEFAULT
        username = self._create_test_user()
        changed_email: EmailStr = "tester.email.changed@company.de"

        my_user: UserDetails = client.users.get(username)
        self.assertEqual(username, my_user.username)
        self.assertNotEqual(my_user.email, changed_email)

        # just update email of user
        my_user_changed: UserDetails = client.users.update_partial(username,
                                                                   {UserUpdateParamKeysEnum.email: changed_email})
        self.assertEqual(my_user_changed.email, changed_email)

        # update again with another mail address, now with the UserDetails object
        another_changed_email: EmailStr = "another.email.changed@company.de"
        my_user_changed.email = another_changed_email
        my_user_changed.disable_ui_access = not bool(my_user_changed.disable_ui_access)
        second_change: UserDetails = client.users.update(username, my_user_changed)
        self.assertEqual(second_change.email, another_changed_email,
                         "result from update with user_details_obj, email does not match")
        self.assertEqual(second_change.disable_ui_access, my_user_changed.disable_ui_access,
                         "result from update with user_details_obj, disable_ui_access does not match")

        # the result of update must be the stored state
        self.assertEqual(client.users.get(username).email, another_changed_email)

    @pytest.mark.order(31)
    def test_31_update_not_existing_user(self) -> None:
        with self.assertRaises(UserNotFoundError):
            TestUsersReal.CLIENT_DEFAULT.users.update_partial(self.NOT_EXISTING_USERNAME,
                                                              {UserUpdateParamKeysEnum.email: "a@company.de"})

    @pytest.mark.order(32)
    def test_32_update_without_data(self) -> None:
        """
        update without data is a programming error and must fail before any request is sent,
        instead of silently sending an empty update.
        """
        client: Artifactory = TestUsersReal.CLIENT_DEFAULT
        username = self._create_test_user()
        before: UserDetails = client.users.get(username)

        with self.assertRaises(ValueError):
            client.users.update(username, None)  # type: ignore[arg-type]

        self.assertEqual(client.users.get(username), before, "user must not be changed")

    @pytest.mark.order(50)
    def test_50_unlock_not_locked_user(self) -> None:
        """
        A locked user can only be created if the security configuration locks users after failed logins.
        Unlocking a user which is not locked must not fail.
        """
        username = self._create_test_user()
        self.logger.info(f"unlock user {username}")
        TestUsersReal.CLIENT_DEFAULT.users.unlock(username)
        self.assertEqual(TestUsersReal.CLIENT_DEFAULT.users.get(username).username, username)

    @pytest.mark.order(51)
    def test_51_unlock_not_existing_user(self) -> None:
        with self.assertRaises(UserNotFoundError):
            TestUsersReal.CLIENT_DEFAULT.users.unlock(self.NOT_EXISTING_USERNAME)


if __name__ == '__main__':
    unittest.main()
