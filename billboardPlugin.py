"""billboardPlugin.py

usdview plugin – Option A: Session Layer + USD Mesh quads

For every prim that carries  billboard:*  custom attributes the plugin:
  1. Renders the text into a PNG (Pillow) saved to a temp directory.
  2. On the session layer, creates a UsdGeom.Mesh quad (_bb_quad) and a
     UsdShade.Material (_bb_mat) as children of that prim.
  3. Every ~33 ms updates the quad's xformOp:orient so it faces the camera.

Usage
-----
    export PXR_PLUGINPATH_NAME=/path/to/usdview_billboard
    usdview scene.usda
"""

import os
import math
import tempfile

print("[BillboardPlugin] module imported")

try:
    from PySide6 import QtCore
except ImportError:
    from PySide2 import QtCore

try:
    from PIL import Image, ImageDraw, ImageFont
    HAS_PIL = True
except ImportError:
    HAS_PIL = False
    print("[BillboardPlugin] Pillow not found – quads will use a flat colour.")

from pxr import Usd, UsdGeom, UsdShade, Sdf, Gf, Tf
from pxr.Usdviewq.plugin import PluginContainer


# Scene units per pixel when sizing the quad.
# Tune this to match your scene scale (default assumes millimetre units).
PIXELS_PER_UNIT = 4.0


# ── text → PNG ────────────────────────────────────────────────────────────────

def _attr(prim, name, default, time=None):
    a = prim.GetAttribute(name)
    if not (a and a.HasValue()):
        return default
    return a.Get(time) if time is not None else a.Get()


def _renderTextToPng(prim, outPath, time=None):
    """Render billboard:* attributes to a PNG.  Returns (pixW, pixH)."""
    text      = _attr(prim, "billboard:text",              "", time)
    fontName  = _attr(prim, "billboard:fontName",          "Arial")
    fontSize  = int(_attr(prim, "billboard:fontSize",      16))
    resolutionScale = max(
        1, int(_attr(prim, "billboard:resolutionScale", 1))
    )
    textColor = _attr(prim, "billboard:textColor",         (1.0, 1.0, 1.0))
    showBg    = _attr(prim, "billboard:showBackground",    True)
    bgColor   = _attr(prim, "billboard:backgroundColor",   (0.0, 0.0, 0.0))
    pad       = int(_attr(prim, "billboard:backgroundPadding", 4))
    showFrame = _attr(prim, "billboard:showFrame",         False)
    frmColor  = _attr(prim, "billboard:frameColor",        (1.0, 1.0, 1.0))
    frmWidth  = int(_attr(prim, "billboard:frameWidth",    1))
    renderFontSize = fontSize * resolutionScale
    renderPad = pad * resolutionScale
    renderFrameWidth = frmWidth * resolutionScale

    def rgba(c, a=255):
        return tuple(int(v * 255) for v in c) + (a,)

    # Font – try requested name, then common Linux fallbacks
    font = None
    for candidate in (
        fontName,
        "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
        "/usr/share/fonts/truetype/liberation/LiberationSans-Regular.ttf",
        "/usr/share/fonts/truetype/freefont/FreeSans.ttf",
    ):
        try:
            font = ImageFont.truetype(candidate, renderFontSize)
            break
        except (IOError, OSError):
            pass
    if font is None:
        font = ImageFont.load_default()

    # Measure text to size the canvas
    probe = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
    spacing = 2 * resolutionScale
    bbox  = probe.multiline_textbbox(
        (0, 0), text, font=font, spacing=spacing
    )
    tw, th = bbox[2] - bbox[0], bbox[3] - bbox[1]
    w,  h  = tw + renderPad * 2, th + renderPad * 2

    img  = Image.new("RGBA", (w, h), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    if showBg:
        draw.rectangle([0, 0, w - 1, h - 1], fill=rgba(bgColor))
    if showFrame:
        draw.rectangle(
            [0, 0, w - 1, h - 1],
            outline=rgba(frmColor),
            width=renderFrameWidth,
        )

    draw.multiline_text(
        (renderPad - bbox[0], renderPad - bbox[1]),
        text,
        font=font,
        fill=rgba(textColor),
        spacing=spacing,
    )
    img.save(outPath)
    return w / resolutionScale, h / resolutionScale


# ── quad builder ──────────────────────────────────────────────────────────────

def _buildQuad(stage, parentPrim, texPath, pixW, pixH, pixelsPerUnit):
    """Create _bb_quad mesh + _bb_mat material under parentPrim on the
    current edit target (call inside a Usd.EditContext targeting the session
    layer).

    The quad lies in the local XY plane (normal = +Z), centred at the origin,
    sized to the texture pixel dimensions scaled by PIXELS_PER_UNIT.

    Returns the UsdGeom.Mesh.
    """
    hw = (pixW / pixelsPerUnit) * 0.5
    hh = (pixH / pixelsPerUnit) * 0.5

    # ── mesh ──────────────────────────────────────────────────────────────────
    mesh = UsdGeom.Mesh.Define(
        stage, parentPrim.GetPath().AppendChild("_bb_quad"))

    mesh.CreatePointsAttr([
        Gf.Vec3f(-hw, -hh, 0.0),
        Gf.Vec3f( hw, -hh, 0.0),
        Gf.Vec3f( hw,  hh, 0.0),
        Gf.Vec3f(-hw,  hh, 0.0),
    ])
    mesh.CreateFaceVertexCountsAttr([4])
    mesh.CreateFaceVertexIndicesAttr([0, 1, 2, 3])
    mesh.CreateNormalsAttr([Gf.Vec3f(0.0, 0.0, 1.0)] * 4)
    mesh.SetNormalsInterpolation(UsdGeom.Tokens.vertex)
    mesh.CreateSubdivisionSchemeAttr(UsdGeom.Tokens.none)
    mesh.CreateDoubleSidedAttr(True)

    # UV primvar
    stVar = UsdGeom.PrimvarsAPI(mesh).CreatePrimvar(
        "st", Sdf.ValueTypeNames.TexCoord2fArray, UsdGeom.Tokens.vertex)
    stVar.Set([
        Gf.Vec2f(0.0, 0.0), Gf.Vec2f(1.0, 0.0),
        Gf.Vec2f(1.0, 1.0), Gf.Vec2f(0.0, 1.0),
    ])

    # Orient and scale ops – updated each frame for camera-facing and optional
    # constant-screen-size behavior.
    scaleOp = mesh.AddScaleOp()
    scaleOp.Set(Gf.Vec3f(1.0))
    orientOp = mesh.AddOrientOp()
    orientOp.Set(Gf.Quatf(1.0, 0.0, 0.0, 0.0))
    mesh.SetXformOpOrder([scaleOp, orientOp])

    # ── material ──────────────────────────────────────────────────────────────
    matRoot = parentPrim.GetPath().AppendChild("_bb_mat")
    mat     = UsdShade.Material.Define(stage, matRoot)

    # UsdPreviewSurface
    pvSurf = UsdShade.Shader.Define(stage, matRoot.AppendChild("PreviewSurface"))
    pvSurf.CreateIdAttr("UsdPreviewSurface")
    pvSurf.CreateInput("roughness", Sdf.ValueTypeNames.Float).Set(1.0)
    pvSurf.CreateInput("metallic",  Sdf.ValueTypeNames.Float).Set(0.0)
    # opacity driven by texture alpha so the PNG background can be transparent
    pvSurf.CreateInput("opacityThreshold", Sdf.ValueTypeNames.Float).Set(0.01)
    mat.CreateSurfaceOutput().ConnectToSource(pvSurf.ConnectableAPI(), "surface")

    # UsdUVTexture
    texSh = UsdShade.Shader.Define(stage, matRoot.AppendChild("DiffuseTex"))
    texSh.CreateIdAttr("UsdUVTexture")
    texSh.CreateInput("file", Sdf.ValueTypeNames.Asset).Set(Sdf.AssetPath(texPath))
    texSh.CreateInput("wrapS",            Sdf.ValueTypeNames.Token).Set("clamp")
    texSh.CreateInput("wrapT",            Sdf.ValueTypeNames.Token).Set("clamp")
    texSh.CreateInput("sourceColorSpace", Sdf.ValueTypeNames.Token).Set("sRGB")
    texSh.CreateOutput("rgb", Sdf.ValueTypeNames.Color3f)
    texSh.CreateOutput("a",   Sdf.ValueTypeNames.Float)

    pvSurf.CreateInput("diffuseColor", Sdf.ValueTypeNames.Color3f).ConnectToSource(
        texSh.ConnectableAPI(), "rgb")
    pvSurf.CreateInput("opacity", Sdf.ValueTypeNames.Float).ConnectToSource(
        texSh.ConnectableAPI(), "a")

    # UsdPrimvarReader_float2 for st
    stSh = UsdShade.Shader.Define(stage, matRoot.AppendChild("TexCoordReader"))
    stSh.CreateIdAttr("UsdPrimvarReader_float2")
    stSh.CreateInput("varname", Sdf.ValueTypeNames.Token).Set("st")
    stSh.CreateOutput("result", Sdf.ValueTypeNames.Float2)
    texSh.CreateInput("st", Sdf.ValueTypeNames.Float2).ConnectToSource(
        stSh.ConnectableAPI(), "result")

    UsdShade.MaterialBindingAPI.Apply(mesh.GetPrim()).Bind(mat)
    return mesh


# ── camera-facing orientation ─────────────────────────────────────────────────

def _cameraFacingQuat(billboardWorldPos, cameraWorldPos, worldUp):
    """Return a Gf.Quatf rotating a +Z-normal quad to face the camera.

    Keeps the billboard upright by aligning its local Y axis to worldUp.

    USD uses the row-vector convention (v' = v * M), so in the rotation
    matrix each row is where the corresponding local axis maps to in world
    space:
        row 0  (local +X)  →  right
        row 1  (local +Y)  →  up
        row 2  (local +Z)  →  toCamera  (the outward normal)
    """
    toCamera = Gf.Vec3d(cameraWorldPos) - Gf.Vec3d(billboardWorldPos)
    if toCamera.GetLength() < 1e-6:
        return Gf.Quatf(1.0, 0.0, 0.0, 0.0)
    toCamera = toCamera.GetNormalized()

    up = Gf.Vec3d(worldUp)
    # Guard against toCamera being parallel to worldUp
    if abs(Gf.Dot(toCamera, up)) > 0.999:
        up = Gf.Vec3d(0.0, 1.0, 0.0) if up[2] > 0.5 else Gf.Vec3d(0.0, 0.0, 1.0)

    # Keep a right-handed basis: right × up = toCamera. The previous cross
    # order produced a reflection (determinant -1), which cannot be represented
    # by the orientation quaternion and left quads nearly edge-on.
    right = Gf.Cross(up, toCamera).GetNormalized()
    up    = Gf.Cross(toCamera, right).GetNormalized()   # reorthogonalise

    m = Gf.Matrix4d(1.0)
    m.SetRow(0, Gf.Vec4d(right[0],    right[1],    right[2],    0.0))
    m.SetRow(1, Gf.Vec4d(up[0],       up[1],       up[2],       0.0))
    m.SetRow(2, Gf.Vec4d(toCamera[0], toCamera[1], toCamera[2], 0.0))

    dq   = m.ExtractRotation().GetQuat()    # Gf.Quaternion (double)
    imag = dq.GetImaginary()                # Gf.Vec3d
    return Gf.Quatf(
        float(dq.GetReal()),
        Gf.Vec3f(float(imag[0]), float(imag[1]), float(imag[2])),
    )


def _worldUnitsPerPixel(gfCamera, distance, viewportHeight):
    """Return world-space height represented by one viewport pixel."""
    if viewportHeight <= 0:
        return None
    windowHeight = abs(float(gfCamera.frustum.window.GetSize()[1]))
    if windowHeight <= 0.0:
        return None
    if gfCamera.projection == Gf.Camera.Perspective:
        verticalFov = float(gfCamera.GetFieldOfView(Gf.Camera.FOVVertical))
        if verticalFov <= 0.0 or distance <= 0.0:
            return None
        visibleHeight = 2.0 * distance * math.tan(
            math.radians(verticalFov) * 0.5
        )
        return visibleHeight / viewportHeight
    return windowHeight / viewportHeight


# ── plugin ────────────────────────────────────────────────────────────────────

class BillboardPlugin(PluginContainer):
    """usdviewq plugin entry point declared in plugInfo.json."""

    REFRESH_MS = 33     # orient update interval (~30 fps)

    def registerPlugins(self, plugRegistry, usdviewApi):
        self._api    = usdviewApi
        self._tmpDir = tempfile.mkdtemp(prefix="usd_billboard_")
        self._quads  = {}       # billboard SdfPath → quad SdfPath
        self._textValues = {}   # billboard SdfPath → rendered text
        self._textureRevision = 0
        self._timer  = None
        self._refreshCounter = 0

    def configureView(self, plugRegistry, plugUIBuilder):
        # Connect to stage-replaced signal (signal name differs across versions)
        for sigName in ("signalStageReplaced", "signalStageOpenedForResync"):
            sig = getattr(self._api.dataModel, sigName, None)
            if sig is not None:
                sig.connect(self._onStageReplaced)
                break

        # Some usdview versions configure plugins before assigning the first
        # stage and do not expose either stage-replaced signal above. Defer the
        # initial scan until the Qt event loop has finished stage setup.
        QtCore.QTimer.singleShot(0, self._onStageReplaced)

    # ── stage events ──────────────────────────────────────────────────────────

    def _onStageReplaced(self):
        self._quads.clear()
        stage = self._api.stage
        if not stage:
            return

        self._syncBillboards(stage)

        print(f"[BillboardPlugin] {len(self._quads)} billboard(s) created.")

        if self._timer is None:
            # PluginContainer instances are not guaranteed to be retained by
            # usdview after setup. Parent the timer to the main window so Qt
            # keeps dynamic billboard discovery alive for the whole session.
            self._timer = QtCore.QTimer(self._api.qMainWindow)
            self._api.qMainWindow._billboardPluginContainer = self
            self._api.qMainWindow._billboardRefreshTimer = self._timer
            self._timer.setInterval(self.REFRESH_MS)
            self._timer.timeout.connect(self._updateOrients)
        self._timer.start()

    # ── quad creation ─────────────────────────────────────────────────────────

    def _syncBillboards(self, stage):
        """Create quads for billboard prims added after the stage was opened."""
        livePaths = set()
        with Usd.EditContext(stage, stage.GetSessionLayer()):
            for prim in stage.Traverse():
                if not prim.HasAttribute("billboard:text"):
                    continue
                path = prim.GetPath()
                livePaths.add(path)
                quadPath = self._quads.get(path)
                if quadPath is None or not stage.GetPrimAtPath(quadPath).IsValid():
                    self._createBillboard(stage, prim)

        for path in tuple(self._quads):
            if path not in livePaths:
                del self._quads[path]
                self._textValues.pop(path, None)

    def _createBillboard(self, stage, prim, time=None):
        # Flatten the prim path into a safe filename
        name    = prim.GetPath().pathString.lstrip("/").replace("/", "_")
        self._textureRevision += 1
        texPath = os.path.join(
            self._tmpDir, f"{name}_{self._textureRevision}.png"
        )

        if HAS_PIL:
            pixW, pixH = _renderTextToPng(prim, texPath, time)
        else:
            pixW, pixH = 256, 64    # fallback size; no texture
            texPath    = ""

        pixelsPerUnit = float(
            _attr(prim, "billboard:pixelsPerUnit", PIXELS_PER_UNIT)
        )
        if pixelsPerUnit <= 0.0:
            pixelsPerUnit = PIXELS_PER_UNIT
        mesh = _buildQuad(
            stage, prim, texPath, pixW, pixH, pixelsPerUnit
        )
        self._quads[prim.GetPath()] = mesh.GetPath()
        self._textValues[prim.GetPath()] = _attr(
            prim, "billboard:text", "", time
        )

    # ── per-frame orient update ───────────────────────────────────────────────

    def _updateOrients(self):
        stage = self._api.stage
        if not stage:
            return

        # Launch and other authoring plugins can add labeled prims without
        # replacing the stage. Rescan twice per second so they get billboards
        # without traversing the stage on every orientation update.
        self._refreshCounter = (self._refreshCounter + 1) % 15
        if self._refreshCounter == 0:
            self._syncBillboards(stage)
        if not self._quads:
            return

        try:
            gfCamera = self._api.currentGfCamera
        except Exception:
            return
        if gfCamera is None:
            return

        # Camera world position = translation of the inverse view matrix
        cameraPos = gfCamera.frustum.ComputeViewMatrix().GetInverse().ExtractTranslation()

        worldUp = (Gf.Vec3d(0.0, 1.0, 0.0)
                   if UsdGeom.GetStageUpAxis(stage) == UsdGeom.Tokens.y
                   else Gf.Vec3d(0.0, 0.0, 1.0))

        time = self._api.frame

        with Usd.EditContext(stage, stage.GetSessionLayer()):
            for primPath, meshPath in self._quads.items():
                prim = stage.GetPrimAtPath(primPath)
                if not prim.IsValid():
                    continue
                text = _attr(prim, "billboard:text", "", time)
                if text != self._textValues.get(primPath):
                    stage.RemovePrim(primPath.AppendChild("_bb_quad"))
                    stage.RemovePrim(primPath.AppendChild("_bb_mat"))
                    self._createBillboard(stage, prim, time)
                    meshPath = self._quads[primPath]
                meshPrim = stage.GetPrimAtPath(meshPath)
                if not meshPrim.IsValid():
                    continue

                worldPos = (UsdGeom.Xformable(prim)
                            .ComputeLocalToWorldTransform(time)
                            .ExtractTranslation())

                screenAligned = bool(
                    _attr(prim, "billboard:screenAligned", False)
                )
                alignmentUp = (
                    gfCamera.frustum.ComputeUpVector()
                    if screenAligned else worldUp
                )
                quat = _cameraFacingQuat(worldPos, cameraPos, alignmentUp)
                meshPrim.GetAttribute("xformOp:orient").Set(quat)

                constantSize = bool(
                    _attr(prim, "billboard:constantScreenSize", False)
                )
                scale = 1.0
                if constantSize:
                    viewportHeight = self._api.viewportSize[1]
                    distance = (Gf.Vec3d(cameraPos) - worldPos).GetLength()
                    worldPerPixel = _worldUnitsPerPixel(
                        gfCamera, distance, viewportHeight
                    )
                    if worldPerPixel is not None:
                        pixelsPerUnit = float(
                            _attr(
                                prim,
                                "billboard:pixelsPerUnit",
                                PIXELS_PER_UNIT,
                            )
                        )
                        if pixelsPerUnit > 0.0:
                            scale = pixelsPerUnit * worldPerPixel
                meshPrim.GetAttribute("xformOp:scale").Set(Gf.Vec3f(scale))


Tf.Type.Define(BillboardPlugin)
