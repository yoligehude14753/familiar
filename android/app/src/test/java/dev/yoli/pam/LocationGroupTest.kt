package dev.yoli.pam

import android.Manifest
import dev.yoli.pam.node.LocationCommands
import dev.yoli.pam.node.NodePolicy
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test

class LocationGroupTest {
    @Test fun locationGroupIsAReadGroupBackedBySystemLocationPermissions() {
        val group = NodePolicy.Group.Location
        assertEquals("location", group.key)
        assertFalse(group.write)
        assertEquals("location", group.sys)
        assertEquals(listOf(Manifest.permission.ACCESS_FINE_LOCATION, Manifest.permission.ACCESS_COARSE_LOCATION), group.sysPerms)
        assertEquals(NodePolicy.Mode.Allow, group.defaultMode)
        assertFalse(group in NodePolicy.Group.OUTWARD)
    }

    @Test fun everyLocationAndGeofenceCommandPassesThroughTheLocationGate() {
        val specs = LocationCommands().specs
        assertEquals(setOf("location.get", "geofence.set", "geofence.remove", "geofence.list"), specs.map { it.name }.toSet())
        specs.forEach { assertEquals(it.name, NodePolicy.Group.Location, it.hitl) }
    }

    @Test fun groupKeysAreUnique() {
        val keys = NodePolicy.Group.entries.map { it.key }
        assertEquals(keys.size, keys.toSet().size)
        assertTrue("location" in keys)
    }
}
