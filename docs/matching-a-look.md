# Matching a look (fitting a movit grade to a reference)

Grade numbers don't transfer between editors: movit has no HLG curve, its "linear" domain is the Rec.709 curve, and
other tools grade in their own spaces. To reproduce an existing look (an older edit, a graded still, a LUT preview),
fit movit's filters to it.

What worked (camera-area colour error 7.2 -> 3.0 dE_ITP, hue error under 0.5 deg on skin and saturated oranges):

1. **Get matched frames.** The same source frames twice: graded by the reference tool, and passed through Shotcut with
   no grade (`render` with `yuv420p10` is a passthrough: about 0.8 dE). Two frames with different content help.
2. **Measure in a perceptual HDR space.** Convert both to ICtCp and use dE_ITP (ITU-R BT.2124). Mask out graphics;
   use only the picture you are grading. A couple of hundred thousand pixels is plenty.
3. **Model the filter chain in numpy** and fit it, instead of rendering for every step:
   - the chain that matched a Lumetri-style grade: `lift_gamma_gain` (shared gamma, per-channel gain) ->
     `saturation` -> `lift_gamma_gain` (lift, gamma, per-channel gain). Saturating between two gammas mimics tools
     that saturate in an encoded domain, which is what gets saturated reds and skin right;
   - movit's `lift_gamma_gain`: in linear light, `x = (gain * (x + lift * (1 - x)))^(1/gamma)` with the lift applied
     in gamma 2.2, per the filter's MLT metadata; `saturation` mixes with Rec.709 luma;
   - fit with `scipy.optimize.least_squares` from several starts, chroma-weighted, with bounds; check that the
     neutral ramp stays smooth.
4. **Verify with real GPU renders**, per region (skin, lips, a saturated object, a neutral wall), not only the mean.

A per-pixel polynomial map reached about 1.5 dE on the fitting pixels, so about 3 is close to what a per-pixel grade
can do against compressed AV1 frames. The values fit one camera and room: refit for new ones.

Simpler and often enough: one `lift_gamma_gain` + `saturation` fitted the same way (dE about 3.3), but saturated
oranges kept about +4 deg of hue error.
