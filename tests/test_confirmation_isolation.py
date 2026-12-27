"""Confirmation isolation tests.

Tests that confirmation tokens are properly isolated between users,
cannot be reused, and that expired tokens are rejected.
"""

import os
import sys
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import state


class ConfirmationIsolationTests(unittest.TestCase):
    """Tests for user isolation in confirmation state."""

    def setUp(self):
        """Clear all confirmation state before each test."""
        state._pending_confirmations.clear()
        state._web_pending_confirmations.clear()

    def test_user_a_cannot_take_user_b_confirmation(self):
        """User A cannot consume a confirmation created for User B."""
        envelope = {
            "tool_name": "desktop_click",
            "tool_input": {"target_text": "OK"},
            "prompt": "Click OK?",
            "user_id": "user-b",
            "expires_at": time.time() + 300,
        }
        state.push_pending_confirmation("tok-123", envelope)

        # User A tries to take User B's confirmation
        result, expired = state.take_pending_confirmation("tok-123", user_id="user-a")
        self.assertIsNone(result, "User A should not get User B's confirmation")
        self.assertFalse(expired)

        # User B can take their own confirmation
        result, expired = state.take_pending_confirmation("tok-123", user_id="user-b")
        self.assertIsNotNone(result, "User B should get their own confirmation")
        self.assertEqual(result["user_id"], "user-b")

    def test_confirmation_token_cannot_be_reused(self):
        """A confirmation token can only be consumed once."""
        envelope = {
            "tool_name": "desktop_click",
            "tool_input": {"target_text": "OK"},
            "prompt": "Click OK?",
            "user_id": "user-a",
            "expires_at": time.time() + 300,
        }
        state.push_pending_confirmation("tok-reuse", envelope)

        # First take succeeds
        result, expired = state.take_pending_confirmation("tok-reuse", user_id="user-a")
        self.assertIsNotNone(result)

        # Second take fails (token already consumed)
        result, expired = state.take_pending_confirmation("tok-reuse", user_id="user-a")
        self.assertIsNone(result)
        self.assertFalse(expired)

    def test_expired_token_is_rejected(self):
        """Expired confirmation tokens are rejected."""
        envelope = {
            "tool_name": "desktop_click",
            "tool_input": {"target_text": "OK"},
            "prompt": "Click OK?",
            "user_id": "user-a",
            "expires_at": time.time() - 1,  # Already expired
        }
        state.push_pending_confirmation("tok-expired", envelope)

        result, expired = state.take_pending_confirmation(
            "tok-expired", user_id="user-a"
        )
        self.assertIsNone(result)
        self.assertTrue(expired)

    def test_peek_expired_token_returns_none(self):
        """peek_pending_confirmation returns None for expired tokens."""
        envelope = {
            "tool_name": "desktop_click",
            "tool_input": {"target_text": "OK"},
            "prompt": "Click OK?",
            "user_id": "user-a",
            "expires_at": time.time() - 1,
        }
        state.push_pending_confirmation("tok-peek-exp", envelope)

        result = state.peek_pending_confirmation("tok-peek-exp")
        self.assertIsNone(result)

    def test_peek_valid_token_returns_envelope(self):
        """peek_pending_confirmation returns the envelope for valid tokens."""
        envelope = {
            "tool_name": "desktop_click",
            "tool_input": {"target_text": "OK"},
            "prompt": "Click OK?",
            "user_id": "user-a",
            "expires_at": time.time() + 300,
        }
        state.push_pending_confirmation("tok-peek-valid", envelope)

        result = state.peek_pending_confirmation("tok-peek-valid")
        self.assertIsNotNone(result)
        self.assertEqual(result["user_id"], "user-a")

    def test_user_id_none_is_rejected_for_user_scoped_token(self):
        """take_pending_confirmation with user_id=None is rejected
        when the token belongs to a specific user (security)."""
        envelope = {
            "tool_name": "desktop_click",
            "tool_input": {"target_text": "OK"},
            "prompt": "Click OK?",
            "user_id": "user-a",
            "expires_at": time.time() + 300,
        }
        state.push_pending_confirmation("tok-no-user", envelope)

        # user_id=None is rejected for a user-scoped token
        result, expired = state.take_pending_confirmation("tok-no-user", user_id=None)
        self.assertIsNone(result)
        self.assertFalse(expired)

    def test_user_id_none_allowed_for_token_without_user_id(self):
        """take_pending_confirmation with user_id=None is allowed
        when the token has no user_id (backward compatibility)."""
        envelope = {
            "tool_name": "desktop_click",
            "tool_input": {"target_text": "OK"},
            "prompt": "Click OK?",
            "expires_at": time.time() + 300,
        }
        state.push_pending_confirmation("tok-no-owner", envelope)

        # No user_id on token, so user_id=None is fine
        result, expired = state.take_pending_confirmation("tok-no-owner", user_id=None)
        self.assertIsNotNone(result)
        self.assertFalse(expired)

    def test_web_confirmation_isolation(self):
        """add_web_pending_confirmation and get_web_pending_confirmations
        are isolated per user."""
        state.add_web_pending_confirmation(
            "user-a",
            "action A",
            {"type": "needs_confirmation", "envelope": {"token": "tok-a"}},
        )
        state.add_web_pending_confirmation(
            "user-b",
            "action B",
            {"type": "needs_confirmation", "envelope": {"token": "tok-b"}},
        )

        results_a = state.get_web_pending_confirmations("user-a")
        results_b = state.get_web_pending_confirmations("user-b")

        self.assertEqual(len(results_a), 1)
        self.assertEqual(results_a[0]["user"], "action A")
        self.assertEqual(len(results_b), 1)
        self.assertEqual(results_b[0]["user"], "action B")

    def test_web_confirmation_remove_isolation(self):
        """remove_web_pending_confirmation only removes for the
        correct user."""
        state.add_web_pending_confirmation(
            "user-a",
            "action A",
            {"type": "needs_confirmation", "envelope": {"token": "tok-a"}},
        )
        state.add_web_pending_confirmation(
            "user-b",
            "action B",
            {"type": "needs_confirmation", "envelope": {"token": "tok-b"}},
        )

        # User A tries to remove User B's token
        state.remove_web_pending_confirmation("tok-b", user_id="user-a")

        # User B's token should still exist
        results_b = state.get_web_pending_confirmations("user-b")
        self.assertEqual(len(results_b), 1)

        # User A removes their own token
        state.remove_web_pending_confirmation("tok-a", user_id="user-a")
        results_a = state.get_web_pending_confirmations("user-a")
        self.assertEqual(len(results_a), 0)

    def test_clear_web_confirmations_isolation(self):
        """clear_web_pending_confirmations only clears for the
        specified user."""
        state.add_web_pending_confirmation(
            "user-a",
            "action A",
            {"type": "needs_confirmation", "envelope": {"token": "tok-a"}},
        )
        state.add_web_pending_confirmation(
            "user-b",
            "action B",
            {"type": "needs_confirmation", "envelope": {"token": "tok-b"}},
        )

        state.clear_web_pending_confirmations("user-a")

        results_a = state.get_web_pending_confirmations("user-a")
        results_b = state.get_web_pending_confirmations("user-b")

        self.assertEqual(len(results_a), 0)
        self.assertEqual(len(results_b), 1)


if __name__ == "__main__":
    unittest.main()
