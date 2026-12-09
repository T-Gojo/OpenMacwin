package com.macwinshare

import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

/** Clipboard nodes announce no role; a peer with any role (an old single-purpose app) gets no clipboard. */
class PeerRoleTest {
    @Test
    fun onlyPeersWithoutARoleAreClipboardNodes() {
        assertTrue(Peer("desk", "Desk", "10.0.0.2", 47821, "fp").isClipboardNode)
        assertFalse(Peer("old", "Old app", "10.0.0.3", 47835, "fp", role = "notifications").isClipboardNode)
    }
}
