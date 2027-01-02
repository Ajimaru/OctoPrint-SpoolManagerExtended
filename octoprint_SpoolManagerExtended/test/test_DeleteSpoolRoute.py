# The answer of DELETE /deleteSpool/<id>. It used to be 200 even if the database could
# not delete the spool, so the edit dialog closed as if the spool was gone.
#
# Run with:  python -m pytest octoprint_SpoolManagerExtended/test/test_DeleteSpoolRoute.py

import inspect
import logging
import unittest
from unittest import mock

import flask

from octoprint_SpoolManagerExtended.api.SpoolManagerAPI import SpoolManagerAPI
from octoprint_SpoolManagerExtended.common.EventBusKeys import EventBusKeys


class _Api(SpoolManagerAPI):
    """The route only; SpoolManagerAPI.__init__ is deliberately not called."""

    def __init__(self, outcome):
        self._logger = logging.getLogger("test")
        self._databaseManager = mock.Mock()
        self._databaseManager.deleteSpool.return_value = outcome
        self._sendPayload2EventBus = mock.Mock()
        self._findSelectedToolIndexForSpool = mock.Mock(return_value=None)


class TestDeleteSpoolRoute(unittest.TestCase):
    def _delete(self, outcome):
        api = _Api(outcome)
        app = flask.Flask(__name__)
        with app.test_request_context("/", method="DELETE"):
            route = inspect.unwrap(SpoolManagerAPI.deleteSpool)
            answer = app.make_response(route(api, 7))
        api._databaseManager.deleteSpool.assert_called_once_with(7)
        return answer, api._sendPayload2EventBus

    def test_aDeletedSpoolIsToldToOtherPlugins(self):
        answer, sendEvent = self._delete(True)

        self.assertEqual(answer.status_code, 200)
        sendEvent.assert_called_once_with(
            EventBusKeys.EVENT_BUS_SPOOL_DELETED, {"databaseId": 7}
        )

    def test_aSpoolThatWasGoneAlreadyIsNoFailure(self):
        # Deleted in another browser: the dialog may close, but nothing happened here.
        answer, sendEvent = self._delete(False)

        self.assertEqual(answer.status_code, 200)
        sendEvent.assert_not_called()

    def test_aSpoolThatCouldNotBeDeletedIsAFailure(self):
        answer, sendEvent = self._delete(None)

        self.assertEqual(answer.status_code, 500)
        self.assertEqual(answer.get_json(), {"error": "Could not delete the spool."})
        sendEvent.assert_not_called()


if __name__ == "__main__":
    unittest.main()
