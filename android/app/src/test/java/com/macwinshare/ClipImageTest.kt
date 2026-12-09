package com.macwinshare

import com.macwinshare.engine.ClipImage
import org.junit.Assert.assertEquals
import org.junit.Assert.assertTrue
import org.junit.Test

class ClipImageTest {
    @Test
    fun smallImageKeepsItsSize() {
        assertEquals(4000 to 3000, ClipImage.fitPixels(4000, 3000))
    }

    @Test
    fun fiftyMegapixelPhotoIsBoundedAndKeepsAspect() {
        val (w, h) = ClipImage.fitPixels(8160, 6144)
        assertTrue(w.toLong() * h <= ClipImage.MAX_PIXELS)
        assertEquals(8160.0 / 6144, w.toDouble() / h, 0.01)
        assertTrue(w.toLong() * h > ClipImage.MAX_PIXELS * 0.98)
    }
}
