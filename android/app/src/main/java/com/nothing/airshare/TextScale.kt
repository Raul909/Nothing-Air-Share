package com.nothing.airshare

import android.content.Context
import android.content.res.ColorStateList
import android.graphics.Typeface
import android.util.TypedValue
import android.view.View
import android.view.ViewGroup
import android.widget.TextView
import androidx.core.content.ContextCompat
import kotlin.math.roundToInt

/**
 * Settings → Text size and Easy-to-read font, applied to every text on a screen.
 *
 * The size multiplies the phone's own font size (Android Settings → Display), so
 * someone who already uses large text gets larger still. Headings grow half as
 * much as body text, as Android 14 does, so they keep fitting on their line.
 * Each view remembers its original look, so applying again never compounds.
 */
object TextScale {
    /** The Text size steps, as multiples of the normal size. */
    val STEPS = floatArrayOf(0.85f, 1.0f, 1.15f, 1.3f, 1.5f, 1.75f)
    private val NAMES = arrayOf("Small", "Default", "Large", "Larger", "Extra large", "Huge")
    const val DEFAULT_STEP = 1
    /** From this combined size (phone × app) the home screen shows one card per row. */
    const val SINGLE_COLUMN_FROM = 1.3f
    /** Views with this tag keep their size: icon glyphs drawn in fixed-size boxes. */
    const val FIXED_TAG = "fixed_size"
    private const val HEADING_SP = 20f

    private class Original(val px: Float, val typeface: Typeface?, val colors: ColorStateList)

    fun factor(ctx: Context) = STEPS[Prefs.textSizeStep(ctx)]

    /** The phone's font size times the app's: decides when the cards stack. */
    fun combined(ctx: Context) = ctx.resources.configuration.fontScale * factor(ctx)

    fun label(step: Int) = "${NAMES[step]} · ${(STEPS[step] * 100).roundToInt()}%"

    /** Restyles [root] and everything inside it with the current settings. */
    fun apply(root: View) {
        val ctx = root.context
        val factor = factor(ctx)
        val easy = Prefs.easyFont(ctx)
        // Easy-to-read also makes the faint greys dark enough to read.
        val faint = intArrayOf(
            ContextCompat.getColor(ctx, R.color.text_secondary),
            ContextCompat.getColor(ctx, R.color.text_tertiary),
            ContextCompat.getColor(ctx, R.color.text_muted),
        )
        val readable = ContextCompat.getColor(ctx, R.color.text_readable)
        walk(root, factor, easy, faint, readable)
    }

    private fun walk(v: View, factor: Float, easy: Boolean, faint: IntArray, readable: Int) {
        if (v is TextView && v.tag != FIXED_TAG) restyle(v, factor, easy, faint, readable)
        if (v is ViewGroup) for (i in 0 until v.childCount) walk(v.getChildAt(i), factor, easy, faint, readable)
    }

    private fun restyle(tv: TextView, factor: Float, easy: Boolean, faint: IntArray, readable: Int) {
        val original = tv.getTag(R.id.text_scale_original) as? Original
            ?: Original(tv.textSize, tv.typeface, tv.textColors).also { tv.setTag(R.id.text_scale_original, it) }

        val metrics = tv.resources.displayMetrics
        val sp = original.px / (metrics.density * tv.resources.configuration.fontScale)
        val f = if (sp >= HEADING_SP) 1f + (factor - 1f) / 2f else factor
        tv.setTextSize(TypedValue.COMPLEX_UNIT_PX, original.px * f)

        tv.typeface = if (easy) {
            Typeface.create(Typeface.SANS_SERIF, original.typeface?.style ?: Typeface.NORMAL)
        } else {
            original.typeface
        }
        tv.setTextColor(
            if (easy && original.colors.defaultColor in faint) ColorStateList.valueOf(readable) else original.colors
        )
    }
}
