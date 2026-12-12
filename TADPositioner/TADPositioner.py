"""TAD Positioner: positions mini-implants (TADs) and other 3D models (STL, PLY, OBJ) on CT scans in 3D Slicer."""

import contextlib
import datetime
import functools
import itertools
import math
import os
import re
import shutil

import ctk
import numpy as np
import qt
import slicer
import vtk
import vtk.util.numpy_support as vtk_np
from slicer.ScriptedLoadableModule import (
    ScriptedLoadableModule,
    ScriptedLoadableModuleLogic,
    ScriptedLoadableModuleTest,
    ScriptedLoadableModuleWidget,
)
from slicer.i18n import tr as _
from slicer.util import VTKObservationMixin

ATTR_LOCKED = "MiniImplantes.Travado"
ATTR_FILE = "MiniImplantes.Arquivo"
ATTR_PIVOT = "MiniImplantes.Pivo"
ATTR_GRID = "MiniImplantes.Grade"  # eixos da grade (3 x 3, coordenadas do modelo), se girada com Shift
ATTR_TRANSFORM = "MiniImplantes.Transformacao"
ATTR_MARGIN = "MiniImplantes.Margem"
ATTR_CUSTOM = "MiniImplantes.SobMedida"  # "rosca transmucoso diâmetro" (mm) do mini-implante gerado

SETTING_ADD_FOLDER = "MiniImplantes/UltimaPastaAdicionar"
SETTING_PLAN_FOLDER = "MiniImplantes/UltimaPastaPlanejamento"
SETTING_CUSTOM = "MiniImplantes/UltimoSobMedida"

COLOR_ACTIVE_2D = (0.90, 0.13, 0.13)
COLOR_OTHERS_2D = (0.55, 0.80, 1.00)
COLOR_HIGHLIGHT = (1.00, 1.00, 1.00)
COLOR_RING_2D = (0.20, 0.55, 1.00)

# Cores dos mini-implantes, na ordem em que são dadas aos novos (nenhuma parecida com o osso).
MINI_IMPLANT_COLORS = (
    ("Gray", (0.80, 0.82, 0.86)),
    ("Cyan", (0.00, 0.78, 0.86)),
    ("Orange", (1.00, 0.55, 0.10)),
    ("Purple", (0.58, 0.35, 0.86)),
    ("Pink", (1.00, 0.45, 0.72)),
    ("Green", (0.25, 0.76, 0.30)),
    ("Blue", (0.20, 0.42, 0.95)),
    ("Red", (0.88, 0.18, 0.18)),
    ("Navy", (0.14, 0.22, 0.55)),
    ("Mint", (0.50, 0.92, 0.75)),
)
COLOR_MENU_COLUMNS = 5
AXIS_COLORS = ((1.00, 0.80, 0.10), (0.20, 0.85, 0.30), (0.20, 0.50, 1.00))  # X, Y, longo eixo

SLOW_FACTOR = 0.2
HISTORY_LIMIT = 100  # passos que dá para desfazer
ACTIVE_CONTOUR_EXTRA = 2  # espessura a mais do contorno do objeto selecionado nos cortes

SLICES_FOLLOW = "follow"
SLICES_ALIGN = "align"
SLICES_STILL = "still"

# Proporções dos controles em relação ao comprimento do objeto.
HANDLE_SCALE = 0.9  # tamanho geral dos controles da vista 3D
RING_RADIUS = 0.75 * HANDLE_SCALE
MOVE_ARROW_POSITION = 1.20 * HANDLE_SCALE
AXIS_LINE_LENGTH = 1.35 * HANDLE_SCALE
SLICE_RING_RADIUS = 0.75  # círculo azul dos cortes

# Até este tamanho (mm) é peça pequena, como um mini-implante; acima (maxila, mandíbula, guia) entra travado.
SMALL_MAXIMUM_SIZE = 30.0

TRANSLATIONS_FOLDER = os.path.join(os.path.dirname(os.path.abspath(__file__)), "Resources", "Translations")
_translator = None
_translatorLanguage = None
DECIMAL_COMMA_LANGUAGES = ("pt", "es", "fr", "de", "it")


def availableTranslations():
    if not os.path.isdir(TRANSLATIONS_FOLDER):
        return []
    return [
        name[len("TADPositioner_"):-len(".qm")]
        for name in sorted(os.listdir(TRANSLATIONS_FOLDER))
        if name.startswith("TADPositioner_") and name.endswith(".qm")
    ]


def moduleLanguage():
    """Idioma do Slicer, se a internacionalização estiver ligada.

    Senão, o primeiro idioma preferido do sistema que tenha tradução. No macOS, o sistema
    informa ao Slicer "inglês" antes dos idiomas escolhidos pela pessoa (o Slicer só vem em
    inglês), por isso a lista inteira de idiomas preferidos é consultada.
    """
    settings = qt.QSettings()
    if str(settings.value("Internationalization/Enabled")).lower() == "true":
        language = settings.value("language") or ""
        if language:
            return str(language)
    available = availableTranslations()
    for uiLanguage in qt.QLocale.system().uiLanguages():
        name = str(uiLanguage).replace("-", "_")
        base = name.split("_")[0]
        for candidate in available:
            if candidate == name or candidate.split("_")[0] == base:
                return candidate
    return qt.QLocale.system().name()


def installTranslation(language=None):
    """Carrega a tradução do módulo (por exemplo, TADPositioner_pt_BR.qm) para o idioma escolhido."""
    global _translator, _translatorLanguage
    if _translator is not None:
        qt.QCoreApplication.removeTranslator(_translator)
        _translator = None
        _translatorLanguage = None
    language = language or moduleLanguage()
    candidates = [language, language.split("_")[0]]
    candidates += [name for name in availableTranslations() if name.split("_")[0] == language.split("_")[0]]
    for candidate in candidates:
        translator = qt.QTranslator()
        if translator.load(os.path.join(TRANSLATIONS_FOLDER, f"TADPositioner_{candidate}.qm")):
            qt.QCoreApplication.installTranslator(translator)
            _translator = translator
            _translatorLanguage = candidate
            return candidate
    return None


def usesDecimalComma():
    """Vírgula decimal nos idiomas que a usam (como o português), quando a tradução está carregada."""
    return _translatorLanguage is not None and _translatorLanguage.split("_")[0] in DECIMAL_COMMA_LANGUAGES


def formatNumber(value, decimals=2):
    text = f"{value:.{decimals}f}"
    return text.replace(".", ",") if usesDecimalComma() else text


def planningFileName():
    return _("planning.mrml")


def fileFilter():
    return _("3D models (*.stl *.ply *.obj)")


class TADPositioner(ScriptedLoadableModule):
    def __init__(self, parent):
        ScriptedLoadableModule.__init__(self, parent)
        installTranslation()
        self.parent.title = _("TAD Positioner")
        self.parent.categories = [slicer.i18n.translate("qSlicerAbstractCoreModule", "Orthodontics")]
        self.parent.contributors = ["Alan Camara Lins (Brazil, Instagram @alancamaralins)"]
        self.parent.helpText = _(
            "Positions mini-implants (TADs) and other 3D models (STL, PLY, OBJ) on the CT scan.<br><br>"
            "<b>List:</b> shows all models in the scene; the selected one is the one that moves. "
            "Locked models do not move. Models that were already in the scene and large ones "
            "(over 30 mm, such as dental arches) arrive locked.<br>"
            "<b>In the 3D view:</b> the rings rotate; the arrows at the ends of the axes move the model; "
            "Shift + arrow or ring moves only the lines, without moving the model. "
            "Dragging the model itself moves it in the screen plane.<br>"
            "<b>In the slice views:</b> drag the center point or the model itself to move in the plane, "
            "drag the blue circle to rotate and use Shift + click to bring the model to the clicked point.<br>"
            "<b>Eyes in the list:</b> show or hide each model in 3D, in the slices, and its safety margin "
            "(a transparent band 0.75 mm around it in the slices).<br>"
            "<b>Create mini-implant:</b> generates a mini-implant with its own design from the chosen "
            "thread length, transmucosal height and diameter.<br>"
            "<b>CT scan in 3D:</b> shows the CT scan in the 3D view, with the same Preset and Shift "
            "as the Volume Rendering module.<br>"
            "<b>Option (Mac) or Alt (Windows)</b> makes the movement slower.<br>"
            "<b>Cmd + Z (Mac) or Ctrl + Z (Windows)</b> undoes what was done in this module; with Shift, it redoes.<br>"
            "<b>Planning:</b> to resume, open the CT scan and drag the {file} file "
            "from the saved folder into Slicer."
        ).format(file=planningFileName())
        self.parent.acknowledgementText = _(
            "Planning support tool. It does not replace the clinician's review "
            "and it is not an approved medical device."
        )


def analyzeGeometry(polyData):
    """Calcula centro, eixos (colunas; o terceiro é o longo eixo), comprimento e diâmetro."""
    triangles = vtk.vtkTriangleFilter()
    triangles.SetInputData(polyData)
    triangles.Update()
    surface = triangles.GetOutput()
    if surface.GetNumberOfCells() == 0:
        raise ValueError(_("The file does not contain a valid surface."))

    points = vtk_np.vtk_to_numpy(surface.GetPoints().GetData()).astype(float)
    cells = vtk_np.vtk_to_numpy(surface.GetPolys().GetConnectivityArray()).reshape(-1, 3)
    a, b, c = points[cells[:, 0]], points[cells[:, 1]], points[cells[:, 2]]
    areas = 0.5 * np.linalg.norm(np.cross(b - a, c - a), axis=1)
    if areas.sum() <= 0:
        raise ValueError(_("The file does not contain a valid surface."))

    # Ponderar pela área evita que a maior densidade de triângulos da rosca desvie o eixo.
    centroids = (a + b + c) / 3.0
    mean = np.average(centroids, axis=0, weights=areas)
    offsets = centroids - mean
    covariance = (offsets * areas[:, None]).T @ offsets / areas.sum()
    _, eigenvectors = np.linalg.eigh(covariance)  # autovalores em ordem crescente

    axes = eigenvectors.copy()
    if np.linalg.det(axes) < 0:
        axes[:, 0] = -axes[:, 0]

    projected = (points - mean) @ axes
    low, high = projected.min(axis=0), projected.max(axis=0)
    center = mean + axes @ ((low + high) / 2.0)
    extents = high - low
    return center, axes, float(extents[2]), float(max(extents[0], extents[1]))


def translationMatrix(vector):
    matrix = np.eye(4)
    matrix[:3, 3] = vector
    return matrix


def rotationMatrix(axis, angle):
    """Matriz 4x4 de rotação (fórmula de Rodrigues) em torno de um eixo pela origem."""
    axis = np.asarray(axis, dtype=float)
    axis = axis / np.linalg.norm(axis)
    x, y, z = axis
    k = np.array([[0, -z, y], [z, 0, -x], [-y, x, 0]])
    matrix = np.eye(4)
    matrix[:3, :3] = np.eye(3) + math.sin(angle) * k + (1 - math.cos(angle)) * (k @ k)
    return matrix


def transformPoint(matrix, point):
    return (matrix @ np.append(np.asarray(point, dtype=float), 1.0))[:3]


def matrixToWorld(transformNode):
    if transformNode is None:
        return np.eye(4)
    matrix = vtk.vtkMatrix4x4()
    transformNode.GetMatrixTransformToWorld(matrix)
    return slicer.util.arrayFromVTKMatrix(matrix)


# ---------------------------------------------------------------------- mini-implante sob medida
# Desenho próprio, gerado por código. Eixo z: ponta em z = 0, cabeça no topo. Medidas em mm.
# A cabeça é sempre igual; só a rosca, o transmucoso e o diâmetro mudam.

HEAD_FLANGE_HEIGHT = 0.60
HEAD_FLANGE_RADIUS = 1.50
HEAD_FLANGE_ROUND = 0.18
HEAD_KEY_HEIGHT = 1.00
HEAD_KEY_CIRCUMRADIUS = 1.21  # sextavado
HEAD_KEY_CORNER = 1.16  # arestas do sextavado levemente quebradas
HEAD_NECK_HEIGHT = 0.45
HEAD_NECK_RADIUS = 0.50
HEAD_BUTTON_HEIGHT = 0.75
HEAD_BUTTON_RADIUS = 1.08
HEAD_SLOT_WIDTH = 0.86  # fenda deitada: cabe fio 0,019 x 0,025" (0,48 x 0,64 mm) com folga
HEAD_SLOT_HEIGHT = 0.66
HEAD_SLOT_CORNER = 0.22  # raio da fresa
HEAD_FILLET = 0.08
TRANSMUCOSAL_TOP_RADIUS = 1.17
HEAD_HEIGHT = HEAD_FLANGE_HEIGHT + HEAD_KEY_HEIGHT + HEAD_NECK_HEIGHT + HEAD_BUTTON_HEIGHT

CUSTOM_LENGTH_RANGE = (4.0, 20.0)
CUSTOM_TRANSMUCOSAL_RANGE = (0.0, 6.0)
CUSTOM_DIAMETER_RANGE = (1.2, 2.5)
CUSTOM_DEFAULTS = (8.0, 2.0, 1.5)
GENERATOR_VOXEL = 0.02
GENERATOR_TRIANGLES = 150000


def _smoothstep(edge0, edge1, x):
    t = np.clip((x - edge0) / (edge1 - edge0), 0.0, 1.0)
    return t * t * (3 - 2 * t)


def _threadProfile(phase):
    """Perfil de um fio ao longo do passo (0..1) -> altura 0..1: flanco, crista plana, flanco, vale."""
    up, crest, down = 0.30, 0.12, 0.38
    height = np.zeros_like(phase)
    rising = phase < up
    height[rising] = phase[rising] / up
    height[(phase >= up) & (phase < up + crest)] = 1.0
    falling = (phase >= up + crest) & (phase < up + crest + down)
    height[falling] = 1.0 - (phase[falling] - up - crest) / down
    return height


def _miniImplantField(x, y, z, length, transmucosal, diameter):
    """Função negativa dentro do mini-implante; a superfície é o nível zero."""
    r = np.sqrt(x * x + y * y)
    theta = np.arctan2(y, x)
    outer = diameter / 2.0
    pitch = 0.43 * diameter
    depth = 0.24 * outer
    tip = 1.25 * diameter

    zThreadTop = length
    zTransTop = length + transmucosal
    zFlangeTop = zTransTop + HEAD_FLANGE_HEIGHT
    zKeyTop = zFlangeTop + HEAD_KEY_HEIGHT
    zNeckTop = zKeyTop + HEAD_NECK_HEIGHT
    zTop = zNeckTop + HEAD_BUTTON_HEIGHT

    radius = np.full_like(r, -1.0)

    # Rosca em hélice, com leve conicidade e ponta afilada (levemente arredondada, sem agulha).
    s = np.clip(z / max(length, 1e-6), 0, 1)
    outerZ = outer * (0.94 + 0.06 * s)
    taper = np.clip(z / tip, 0, 1) ** 0.75
    core = np.maximum((outerZ - depth) * taper, 0.06)
    phase = np.mod((z - pitch * theta / (2 * math.pi)) / pitch, 1.0)
    thread = core + depth * taper * _threadProfile(phase)
    fade = 1.0 - _smoothstep(zThreadTop - 0.6 * pitch, zThreadTop, z)  # o fio some junto ao transmucoso
    threadRadius = core + (thread - core) * fade + (outerZ - core) * (1 - fade)
    mask = (z >= 0) & (z < zThreadTop)
    radius[mask] = threadRadius[mask]

    # Transmucoso liso, em forma de trompete.
    if transmucosal > 0:
        top = max(TRANSMUCOSAL_TOP_RADIUS, outer + 0.12)
        u = np.clip((z - zThreadTop) / transmucosal, 0, 1)
        trans = outer + (top - outer) * u ** 2.2
        mask = (z >= zThreadTop) & (z < zTransTop)
        radius[mask] = trans[mask]

    # Flange arredondada.
    mask = (z >= zTransTop) & (z < zFlangeTop)
    dz = np.minimum(z - zTransTop, zFlangeTop - z)
    flange = HEAD_FLANGE_RADIUS - HEAD_FLANGE_ROUND + np.sqrt(
        np.clip(HEAD_FLANGE_ROUND ** 2 - np.clip(HEAD_FLANGE_ROUND - dz, 0, None) ** 2, 0, None)
    )
    radius[mask] = flange[mask]

    # Chave sextavada (faces planas voltadas para +x e -x, por onde passa a fenda).
    mask = (z >= zFlangeTop) & (z < zKeyTop)
    apothem = HEAD_KEY_CIRCUMRADIUS * math.cos(math.pi / 6)
    local = np.mod(theta + math.pi / 6, math.pi / 3) - math.pi / 6
    key = np.minimum(apothem / np.cos(local), HEAD_KEY_CORNER)
    edge = np.minimum(z - zFlangeTop, zKeyTop - z)
    key = key - np.clip(0.06 - edge, 0, None)  # chanfro leve em cima e embaixo
    radius[mask] = key[mask]

    # Pescoço com concordâncias.
    mask = (z >= zKeyTop) & (z < zNeckTop)
    d = np.minimum(z - zKeyTop, zNeckTop - z)
    neck = HEAD_NECK_RADIUS + HEAD_FILLET - np.sqrt(np.clip(HEAD_FILLET ** 2 - np.clip(HEAD_FILLET - d, 0, None) ** 2, 0, None))
    radius[mask] = neck[mask]

    # Botão: elipsoide achatado.
    mask = (z >= zNeckTop) & (z <= zTop)
    centerZ = zNeckTop + HEAD_BUTTON_HEIGHT * 0.42
    half = np.where(z >= centerZ, zTop - centerZ, centerZ - zNeckTop)
    v = np.clip(1 - ((z - centerZ) / half) ** 2, 0, None)
    button = np.maximum(HEAD_BUTTON_RADIUS * np.sqrt(v), HEAD_NECK_RADIUS * (z < centerZ))
    radius[mask] = button[mask]

    f = r - radius
    f = np.where((z < 0) | (z > zTop), np.maximum(f, 0.05), f)

    # Fenda retangular com cantos de fresa atravessando a chave (ao longo de x).
    slotCenter = zFlangeTop + HEAD_KEY_HEIGHT / 2
    qy = np.abs(y) - (HEAD_SLOT_WIDTH / 2 - HEAD_SLOT_CORNER)
    qz = np.abs(z - slotCenter) - (HEAD_SLOT_HEIGHT / 2 - HEAD_SLOT_CORNER)
    slot = (
        np.sqrt(np.clip(qy, 0, None) ** 2 + np.clip(qz, 0, None) ** 2)
        + np.minimum(np.maximum(qy, qz), 0)
        - HEAD_SLOT_CORNER
    )
    return np.maximum(f, -slot)


def openEdgeCount(polyData):
    edges = vtk.vtkFeatureEdges()
    edges.SetInputData(polyData)
    edges.BoundaryEdgesOn()
    edges.NonManifoldEdgesOn()
    edges.FeatureEdgesOff()
    edges.ManifoldEdgesOff()
    edges.Update()
    return edges.GetOutput().GetNumberOfCells()


def _reduceClosed(polyData, targetTriangles):
    """Reduz os triângulos mantendo a malha fechada; tenta alvos vizinhos se a redução abrir algo."""
    count = polyData.GetNumberOfCells()
    if not targetTriangles or count <= targetTriangles:
        return polyData
    for factor in (1.0, 0.97, 1.03, 0.94, 1.06, 0.9, 1.1):
        decimate = vtk.vtkQuadricDecimation()
        decimate.SetInputData(polyData)
        decimate.SetTargetReduction(1.0 - min(0.99, targetTriangles * factor / count))
        decimate.VolumePreservationOn()
        decimate.Update()
        if openEdgeCount(decimate.GetOutput()) == 0:
            return decimate.GetOutput()
    return polyData


def makeMiniImplant(length, transmucosal, diameter, voxel=GENERATOR_VOXEL, targetTriangles=GENERATOR_TRIANGLES):
    """Superfície fechada do mini-implante (rosca, transmucoso e cabeça), ponta em z = 0."""
    total = length + transmucosal + HEAD_HEIGHT
    half = max(HEAD_FLANGE_RADIUS, diameter / 2) + 0.1
    nx = int(math.ceil(2 * half / voxel)) + 1
    nz = int(math.ceil((total + 0.2) / voxel)) + 1
    xs = -half + voxel * np.arange(nx)
    zs = -0.1 + voxel * np.arange(nz)
    volume = np.empty((nz, nx, nx), dtype=np.float32)
    gridX, gridY = np.meshgrid(xs, xs, indexing="xy")
    for k0 in range(0, nz, 64):
        k1 = min(nz, k0 + 64)
        shape = (k1 - k0, nx, nx)
        volume[k0:k1] = _miniImplantField(
            np.broadcast_to(gridX, shape), np.broadcast_to(gridY, shape),
            np.broadcast_to(zs[k0:k1][:, None, None], shape), length, transmucosal, diameter,
        )
    image = vtk.vtkImageData()
    image.SetDimensions(nx, nx, nz)
    image.SetSpacing(voxel, voxel, voxel)
    image.SetOrigin(-half, -half, -0.1)
    image.GetPointData().SetScalars(vtk_np.numpy_to_vtk(volume.ravel(), deep=True, array_type=vtk.VTK_FLOAT))

    surface = vtk.vtkFlyingEdges3D()
    surface.SetInputData(image)
    surface.SetValue(0, 0.0)
    surface.ComputeNormalsOff()
    surface.ComputeScalarsOff()  # senão o Slicer colore o modelo por um valor interno
    smooth = vtk.vtkWindowedSincPolyDataFilter()
    smooth.SetInputConnection(surface.GetOutputPort())
    smooth.SetNumberOfIterations(12)
    smooth.SetPassBand(0.1)
    smooth.NonManifoldSmoothingOn()
    smooth.NormalizeCoordinatesOn()
    smooth.FeatureEdgeSmoothingOff()
    smooth.BoundarySmoothingOff()
    smooth.Update()
    polyData = _reduceClosed(smooth.GetOutput(), targetTriangles)

    normals = vtk.vtkPolyDataNormals()
    normals.SetInputData(polyData)
    normals.ConsistencyOn()
    normals.AutoOrientNormalsOn()
    normals.SplittingOff()
    normals.Update()
    result = vtk.vtkPolyData()
    result.DeepCopy(normals.GetOutput())
    return result


def formatMeasure(value):
    """1.5 -> "1,5" (ou "1.5"), 10.0 -> "10": sem zeros sobrando."""
    text = f"{value:.2f}".rstrip("0").rstrip(".")
    return text.replace(".", ",") if usesDecimalComma() else text


def miniImplantName(length, transmucosal, diameter):
    """Nome curto na lista: Ø diâmetro × comprimento da rosca × transmucoso (por exemplo, "Ø1,5 × C8 × T2")."""
    return _("Ø{diameter} × L{length} × T{transmucosal}").format(
        diameter=formatMeasure(diameter), length=formatMeasure(length), transmucosal=formatMeasure(transmucosal)
    )


def isAutomaticName(name, size):
    """O nome ainda é o automático das medidas `size` (com ou sem " (2)", " (3)"...)?"""
    base = re.sub(r" \(\d+\)$", "", name)
    # Mini-implantes criados com o nome comprido da primeira versão também ganham o nome novo.
    return base == miniImplantName(*size) or base.startswith(("Mini-implant Ø", "Mini-implante Ø"))


# ---------------------------------------------------------------------- margem de segurança

SAFETY_MARGIN = 0.75  # mm em volta do objeto, nos cortes
COLOR_MARGIN = (1.00, 0.60, 0.10)
MARGIN_OPACITY = 0.35
VOLUME_RENDERING_PRESET = "CT-Bone"  # usado só quando a tomografia ainda não tem renderização 3D


def offsetSurface(polyData, distance, maximumSamples=2.5e6):
    """Superfície a `distance` mm por fora do objeto (distância medida em 3D)."""
    simplified = polyData
    if polyData.GetNumberOfCells() > 30000:  # detalhes finos não mudam uma margem de 0,75 mm
        decimate = vtk.vtkQuadricDecimation()
        decimate.SetInputData(polyData)
        decimate.SetTargetReduction(1.0 - 30000.0 / polyData.GetNumberOfCells())
        decimate.Update()
        simplified = decimate.GetOutput()
    distanceFunction = vtk.vtkImplicitPolyDataDistance()
    distanceFunction.SetInput(simplified)
    bounds = np.array(polyData.GetBounds(), dtype=float)
    pad = distance + 0.5
    low, high = bounds[0::2] - pad, bounds[1::2] + pad
    voxel = max(0.06, (float(np.prod(high - low)) / maximumSamples) ** (1.0 / 3.0))
    dimensions = [int(math.ceil((h - l) / voxel)) + 1 for l, h in zip(low, high)]
    sample = vtk.vtkSampleFunction()
    sample.SetImplicitFunction(distanceFunction)
    sample.SetModelBounds(low[0], high[0], low[1], high[1], low[2], high[2])
    sample.SetSampleDimensions(dimensions)
    sample.SetOutputScalarTypeToFloat()
    sample.ComputeNormalsOff()
    surface = vtk.vtkFlyingEdges3D()
    surface.SetInputConnection(sample.GetOutputPort())
    surface.SetValue(0, distance)
    surface.ComputeNormalsOff()
    surface.Update()
    result = vtk.vtkPolyData()
    result.DeepCopy(surface.GetOutput())
    return result


def isSceneObject(node):
    """Modelos que aparecem na lista: os visíveis ao usuário e com superfície."""
    if node is None or not node.IsA("vtkMRMLModelNode") or node.GetScene() is None:
        return False
    if node.GetHideFromEditors():
        return False
    polyData = node.GetPolyData()
    return polyData is not None and polyData.GetNumberOfPoints() > 0


def isLargeModel(polyData):
    """Maxila, mandíbula, guia: peça grande, que não deve sair do lugar sem querer."""
    bounds = np.array(polyData.GetBounds()).reshape(3, 2)
    return bool((bounds[:, 1] - bounds[:, 0]).max() > SMALL_MAXIMUM_SIZE)


class SceneObject:
    """Um objeto da cena (modelo) que o módulo pode mover.

    A posição fica em uma transformação própria do módulo, criada só no primeiro movimento.
    Se o modelo já estava sob outra transformação, ela é mantida acima da do módulo.
    """

    _identifiers = itertools.count(1)

    def __init__(self, modelNode, identifier=None):
        self.modelNode = modelNode
        self.identifier = identifier or next(self._identifiers)  # o mesmo se for apagado e voltar com o desfazer
        self._geometry = None
        self._pivot = None
        self._obbTree = None
        self._distance = None
        self._margin = None
        self._grid = None

    # -------------------------------------------------- estado salvo no próprio nó

    @property
    def name(self):
        return self.modelNode.GetName()

    @property
    def locked(self):
        return self.modelNode.GetAttribute(ATTR_LOCKED) == "1"

    def setLocked(self, locked):
        self.modelNode.SetAttribute(ATTR_LOCKED, "1" if locked else "0")

    def canMove(self):
        parent = self.modelNode.GetParentTransformNode()
        return parent is None or parent.IsTransformToWorldLinear()

    def movable(self):
        return not self.locked and self.canMove()

    # -------------------------------------------------- geometria (calculada só quando precisa)

    def _ensureGeometry(self):
        if self._geometry is None:
            self._geometry = analyzeGeometry(self.modelNode.GetPolyData())
            self._readPivot()
        return self._geometry

    def _readPivot(self):
        if self._geometry is None:
            return  # lido junto com a geometria
        stored = self.modelNode.GetAttribute(ATTR_PIVOT)
        try:
            self._pivot = np.array([float(value) for value in stored.split()]) if stored else None
        except ValueError:
            self._pivot = None
        if self._pivot is None or self._pivot.shape != (3,):
            self._pivot = self._geometry[0].copy()

    @property
    def center(self):
        return self._ensureGeometry()[0]

    @property
    def axes(self):
        return self._ensureGeometry()[1]

    @property
    def length(self):
        return self._ensureGeometry()[2]

    @property
    def diameter(self):
        return self._ensureGeometry()[3]

    @property
    def pivot(self):
        self._ensureGeometry()
        return self._pivot

    @pivot.setter
    def pivot(self, value):
        self._ensureGeometry()
        self._pivot = np.asarray(value, dtype=float).copy()
        self.modelNode.SetAttribute(ATTR_PIVOT, " ".join(f"{v:.6f}" for v in self._pivot))

    # -------------------------------------------------- grade (linhas, setas e círculos do 3D)

    @property
    def gridAxes(self):
        """Eixos da grade em coordenadas do modelo: os do objeto, ou os girados com Shift + círculo."""
        if self._grid is None:
            stored = self.modelNode.GetAttribute(ATTR_GRID)
            try:
                values = np.array([float(value) for value in stored.split()]) if stored else np.zeros(0)
            except ValueError:
                values = np.zeros(0)
            self._grid = values.reshape(3, 3) if values.size == 9 else False
        return self.axes if self._grid is False else self._grid

    def rotateGrid(self, axis, angle):
        """Gira só a grade em torno do centro do giro; o objeto não se move."""
        linear = self.matrix()[:3, :3]
        turned = np.linalg.inv(linear) @ rotationMatrix(axis, angle)[:3, :3] @ linear @ self.gridAxes
        u, _s, vt = np.linalg.svd(turned)  # mantém os eixos perpendiculares após muitos passos
        self._grid = u @ vt
        self.modelNode.SetAttribute(ATTR_GRID, " ".join(f"{value:.9f}" for value in self._grid.ravel()))

    def gridMoved(self):
        """A grade está fora do lugar (centro ou inclinação diferentes dos do objeto)?"""
        return not (
            np.allclose(self.pivot, self.center, atol=1e-4) and np.allclose(self.gridAxes, self.axes, atol=1e-5)
        )

    def resetGrid(self):
        self.pivot = self.center
        self.modelNode.RemoveAttribute(ATTR_GRID)
        self._grid = None

    # -------------------------------------------------- posição

    def ownTransform(self):
        parent = self.modelNode.GetParentTransformNode()
        if parent is not None and parent.GetAttribute(ATTR_TRANSFORM) == "1":
            return parent
        return None

    def _ensureOwnTransform(self):
        own = self.ownTransform()
        if own is not None:
            return own
        own = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLLinearTransformNode", _("{name} (position)").format(name=self.name))
        own.SetAttribute(ATTR_TRANSFORM, "1")
        previous = self.modelNode.GetParentTransformNode()
        if previous is not None:
            own.SetAndObserveTransformNodeID(previous.GetID())
        self.modelNode.SetAndObserveTransformNodeID(own.GetID())
        return own

    def matrix(self):
        """Matriz do modelo para as coordenadas do exame."""
        return matrixToWorld(self.modelNode.GetParentTransformNode())

    def setMatrix(self, matrix):
        own = self._ensureOwnTransform()
        outer = matrixToWorld(own.GetParentTransformNode())
        own.SetMatrixTransformToParent(slicer.util.vtkMatrixFromArray(np.linalg.inv(outer) @ matrix))

    def frameMatrix(self, grid=False):
        """Eixos do objeto (ou da grade) + centro do giro, em coordenadas do exame."""
        frame = np.eye(4)
        frame[:3, :3] = self.gridAxes if grid else self.axes
        frame[:3, 3] = self.pivot
        return self.matrix() @ frame

    def pivotWorld(self):
        return transformPoint(self.matrix(), self.pivot)

    def centerWorld(self):
        return transformPoint(self.matrix(), self.center)

    def translate(self, vector):
        self.setMatrix(translationMatrix(vector) @ self.matrix())

    def rotate(self, axis, angle):
        pivot = self.pivotWorld()
        change = translationMatrix(pivot) @ rotationMatrix(axis, angle) @ translationMatrix(-pivot)
        self.setMatrix(change @ self.matrix())

    def setPivotWorld(self, point):
        self.pivot = transformPoint(np.linalg.inv(self.matrix()), point)

    # -------------------------------------------------- estado para desfazer e refazer

    def state(self):
        """O que os passos do histórico guardam. As superfícies vão por referência: o módulo nunca as edita."""
        own = self.ownTransform()
        local = vtk.vtkMatrix4x4()
        if own is not None:
            own.GetMatrixTransformToParent(local)
        return {
            "surface": self.modelNode.GetPolyData(),
            "name": self.name,
            "size": self.modelNode.GetAttribute(ATTR_CUSTOM),
            "position": slicer.util.arrayFromVTKMatrix(local),
            "pivot": self.modelNode.GetAttribute(ATTR_PIVOT),
            "grid": self.modelNode.GetAttribute(ATTR_GRID),
            "locked": self.locked,
            "color": self.color(),
            "margin": self._margin,
        }

    @staticmethod
    def changedKeys(before, after):
        """Campos que mudaram entre dois estados (a margem calculada não conta como mudança)."""
        changed = []
        for key, value in before.items():
            if key == "margin":
                continue
            if key == "surface":
                same = value is after[key]
            elif key == "position":
                same = np.allclose(value, after[key], rtol=0.0, atol=1e-9)
            else:
                same = value == after[key]
            if not same:
                changed.append(key)
        return changed

    def restore(self, state, keys):
        def setAttribute(name, value):
            if value is None:
                self.modelNode.RemoveAttribute(name)
            else:
                self.modelNode.SetAttribute(name, value)

        if "surface" in keys:
            self.replaceSurface(state["surface"])
            self._margin = state["margin"]
        if "name" in keys:
            self.modelNode.SetName(state["name"])
        if "size" in keys:
            setAttribute(ATTR_CUSTOM, state["size"])
        if "position" in keys:
            self._ensureOwnTransform().SetMatrixTransformToParent(slicer.util.vtkMatrixFromArray(state["position"]))
        if "pivot" in keys:
            setAttribute(ATTR_PIVOT, state["pivot"])
            self._readPivot()
        if "grid" in keys:
            setAttribute(ATTR_GRID, state["grid"])
            self._grid = None
        if "locked" in keys:
            self.setLocked(state["locked"])
        if "color" in keys and state["color"] is not None and self.modelNode.GetDisplayNode() is not None:
            self.modelNode.GetDisplayNode().SetColor(state["color"])

    def color(self):
        display = self.modelNode.GetDisplayNode()
        return tuple(round(value, 6) for value in display.GetColor()) if display is not None else None

    # -------------------------------------------------- seleção pelo mouse

    def rayHit(self, start, end):
        """Ponto da superfície mais próximo de `start` atingido pelo raio, ou None."""
        if self._obbTree is None:
            self._obbTree = vtk.vtkOBBTree()
            self._obbTree.SetDataSet(self.modelNode.GetPolyData())
            self._obbTree.BuildLocator()
        matrix = self.matrix()
        inverse = np.linalg.inv(matrix)
        points = vtk.vtkPoints()
        self._obbTree.IntersectWithLine(
            transformPoint(inverse, start).tolist(), transformPoint(inverse, end).tolist(), points, None
        )
        if points.GetNumberOfPoints() == 0:
            return None
        hits = [transformPoint(matrix, points.GetPoint(index)) for index in range(points.GetNumberOfPoints())]
        return min(hits, key=lambda point: np.linalg.norm(point - np.asarray(start)))

    def rayHits(self, start, end):
        return self.rayHit(start, end) is not None

    # -------------------------------------------------- visibilidade

    def _display(self):
        return self.modelNode.GetDisplayNode()

    def visible3D(self):
        display = self._display()
        return display is not None and bool(display.GetVisibility()) and bool(display.GetVisibility3D())

    def visibleInSlices(self):
        display = self._display()
        return display is not None and bool(display.GetVisibility()) and bool(display.GetVisibility2D())

    # -------------------------------------------------- mini-implante sob medida

    def customSize(self):
        """(rosca, transmucoso, diâmetro) se for um mini-implante gerado pelo módulo; senão None."""
        stored = self.modelNode.GetAttribute(ATTR_CUSTOM)
        try:
            values = tuple(float(value) for value in stored.split()) if stored else ()
        except ValueError:
            values = ()
        return values if len(values) == 3 else None

    def replaceSurface(self, polyData):
        self.modelNode.SetAndObservePolyData(polyData)
        self._geometry = None
        self._pivot = None
        self._obbTree = None
        self._distance = None
        self._margin = None

    # -------------------------------------------------- margem de segurança

    @property
    def showMargin(self):
        return self.modelNode.GetAttribute(ATTR_MARGIN) == "1"

    def setShowMargin(self, show):
        self.modelNode.SetAttribute(ATTR_MARGIN, "1" if show else "0")

    def marginSurface(self):
        """Superfície da margem em coordenadas do modelo (calculada uma vez)."""
        if self._margin is None:
            self._margin = offsetSurface(self.modelNode.GetPolyData(), SAFETY_MARGIN)
        return self._margin

    def distanceToSurface(self, point):
        if self._distance is None:
            self._distance = vtk.vtkImplicitPolyDataDistance()
            self._distance.SetInput(self.modelNode.GetPolyData())
        local = transformPoint(np.linalg.inv(self.matrix()), point)
        return self._distance.EvaluateFunction(local.tolist())


class View3D:
    def __init__(self, widget):
        self.view = widget.threeDView()
        self.interactor = self.view.interactorStyle().GetInteractor()
        self.renderer = self.view.renderWindow().GetRenderers().GetItemAsObject(0)
        self.tags = {}


class View2D:
    def __init__(self, name, widget):
        self.name = name
        self.view = widget.sliceView()
        self.sliceNode = widget.mrmlSliceNode()
        self.interactor = self.view.interactorStyle().GetInteractor()
        self.renderer = self.view.renderWindow().GetRenderers().GetItemAsObject(0)
        self.tags = {}
        self.sliceTag = None
        self.margin = self._makeActor(COLOR_MARGIN)
        self.margin.GetProperty().SetOpacity(MARGIN_OPACITY)
        self.circle = self._makeActor(COLOR_RING_2D)
        self.point = self._makeActor(COLOR_ACTIVE_2D)
        self.others = self._makeActor(COLOR_OTHERS_2D)
        self.hover = None

    def _makeActor(self, color):
        polyData = vtk.vtkPolyData()
        mapper = vtk.vtkPolyDataMapper2D()
        mapper.SetInputData(polyData)
        actor = vtk.vtkActor2D()
        actor.SetMapper(mapper)
        actor.GetProperty().SetColor(color)
        actor.SetVisibility(False)
        self.renderer.AddActor2D(actor)
        return actor

    def actors(self):
        return (self.margin, self.circle, self.point, self.others)


def devicePixelRatio(view):
    width = view.width
    if not width:
        return 1.0
    return max(1.0, view.renderWindow().GetSize()[0] / float(width))


def undoable(method):
    """A chamada inteira vira um passo do histórico de desfazer."""

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self.step():
            return method(self, *args, **kwargs)

    return wrapper


class TADPositionerLogic(ScriptedLoadableModuleLogic):
    """Mantém os objetos da cena e trata a interação com o mouse nas vistas."""

    def __init__(self):
        ScriptedLoadableModuleLogic.__init__(self)
        self.objects = []
        self.active = None
        self.adjustEnabled = True
        self.showInSlices = True
        self.slicesMode = SLICES_STILL
        self.onActiveChanged = None
        self.onGridChanged = None
        self.onHistoryChanged = None
        self.undoSteps = []
        self.redoSteps = []
        self._stepDepth = 0
        self._dragBefore = None
        self.views3D = {}
        self.views2D = {}
        self.handleNodes = {}
        self.handleTransform = None
        self.handleLength = None
        self.hoverHandle = None
        self.drag = None
        self.swallowInteractor = None
        self.savedSliceMatrices = {}
        self.originalContour = {}
        self.originalVisibility2D = {}
        self.setupViews()

    # ------------------------------------------------------------------ objetos da cena

    def objectFor(self, modelNode):
        for sceneObject in self.objects:
            if sceneObject.modelNode is modelNode:
                return sceneObject
        return None

    @staticmethod
    def uniqueName(base):
        used = {node.GetName() for node in slicer.util.getNodesByClass("vtkMRMLModelNode")}
        if base not in used:
            return base
        number = 2
        while f"{base} ({number})" in used:
            number += 1
        return f"{base} ({number})"

    # ------------------------------------------------------------------ desfazer e refazer
    #
    # Cada passo guarda, por objeto, o estado antes e depois (None = não existia). Só os campos que
    # mudaram naquele passo são devolvidos: o que foi feito fora do módulo não é tocado.

    def _states(self):
        return {sceneObject.identifier: sceneObject.state() for sceneObject in self.objects}

    @contextlib.contextmanager
    def step(self):
        """Tudo o que muda dentro do bloco vira um único passo do histórico."""
        before = self._states() if self._stepDepth == 0 else None
        self._stepDepth += 1
        try:
            yield
        finally:
            self._stepDepth -= 1
            if before is not None:
                self._record(before)

    def _record(self, before, removed=None):
        after = self._states()
        changes = dict(removed or {})
        for identifier, state in after.items():
            if identifier not in before:
                changes[identifier] = (None, state)
            elif SceneObject.changedKeys(before[identifier], state):
                changes[identifier] = (before[identifier], state)
        if changes:
            self.undoSteps = (self.undoSteps + [changes])[-HISTORY_LIMIT:]
            self.redoSteps = []
            self._historyChanged()

    def _historyChanged(self):
        if self.onHistoryChanged:
            self.onHistoryChanged()

    def clearHistory(self):
        self.undoSteps, self.redoSteps, self._dragBefore = [], [], None
        self._historyChanged()

    def _dropFromHistory(self, identifier):
        """O objeto foi apagado fora do módulo: os passos dele deixam de valer."""
        for steps in (self.undoSteps, self.redoSteps):
            for changes in steps:
                changes.pop(identifier, None)
            steps[:] = [changes for changes in steps if changes]
        self._historyChanged()

    def _beginDrag(self, drag):
        self._dragBefore = self._states()
        self.drag = drag

    def _endDrag(self):
        """Um arraste inteiro é um passo só."""
        self.drag = None
        before, self._dragBefore = self._dragBefore, None
        if before is not None and self._stepDepth == 0:
            self._record(before)

    def undo(self):
        return self._travel(self.undoSteps, self.redoSteps, 0)

    def redo(self):
        return self._travel(self.redoSteps, self.undoSteps, 1)

    def _travel(self, source, destination, side):
        if self.drag is not None or not source:
            return False
        changes = source.pop()
        touched = None
        moved = False
        for identifier, change in list(changes.items()):
            target, current = change[side], change[1 - side]
            sceneObject = next((item for item in self.objects if item.identifier == identifier), None)
            if target is None:
                if sceneObject is not None:
                    # Guarda o objeto completo para que o caminho de volta o recrie igual.
                    full = self._fullState(sceneObject)
                    changes[identifier] = (None, full) if side == 0 else (full, None)
                    self._delete(sceneObject)
            elif current is None:
                if sceneObject is None:
                    touched = self._recreate(identifier, target)
            elif sceneObject is not None:
                sceneObject.restore(target, SceneObject.changedKeys(current, target))
                touched, moved = sceneObject, True
        destination.append(changes)
        if touched is None and self.active is None:  # o selecionado sumiu: passa para outro destravado
            touched = next((item for item in reversed(self.objects) if item.movable()), None)
        if touched is not None:
            self.active = touched
        self._refreshAll()
        if moved:
            self._afterMove()
        if self.onActiveChanged:
            self.onActiveChanged(self.active)
        self._historyChanged()
        return True

    def _fullState(self, sceneObject):
        """Estado com tudo o que é preciso para recriar o objeto depois de apagado."""
        state = sceneObject.state()
        node = sceneObject.modelNode
        own = sceneObject.ownTransform()
        outer = own.GetParentTransformNode() if own is not None else node.GetParentTransformNode()
        display = slicer.vtkMRMLModelDisplayNode()
        original = node.GetDisplayNode()
        if original is not None:
            display.CopyContent(original)
            key = id(node)
            display.SetSliceIntersectionThickness(
                self.originalContour.get(key, original.GetSliceIntersectionThickness())
            )
            display.SetVisibility2D(self.originalVisibility2D.get(key, original.GetVisibility2D()))
        state.update(
            display=display,
            outer=outer,
            file=node.GetAttribute(ATTR_FILE),
            showMargin=node.GetAttribute(ATTR_MARGIN),
            index=self.objects.index(sceneObject),
        )
        return state

    def _recreate(self, identifier, state):
        node = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLModelNode", state["name"])
        node.SetAndObservePolyData(state["surface"])
        for attribute, value in ((ATTR_FILE, state["file"]), (ATTR_MARGIN, state["showMargin"])):
            if value is not None:
                node.SetAttribute(attribute, value)
        node.CreateDefaultDisplayNodes()
        node.GetDisplayNode().CopyContent(state["display"])
        if state["outer"] is not None and state["outer"].GetScene() is not None:
            node.SetAndObserveTransformNodeID(state["outer"].GetID())
        sceneObject = self._register(node, locked=state["locked"], identifier=identifier)
        keys = ["size", "pivot", "grid"]
        if not np.allclose(state["position"], np.eye(4), rtol=0.0, atol=1e-12):
            keys.append("position")
        sceneObject.restore(state, keys)
        sceneObject._margin = state["margin"]
        self.objects.remove(sceneObject)
        self.objects.insert(min(state["index"], len(self.objects)), sceneObject)
        return sceneObject

    def _register(self, modelNode, locked, showContour=False, identifier=None):
        sceneObject = SceneObject(modelNode, identifier)
        if modelNode.GetAttribute(ATTR_LOCKED) is None:
            sceneObject.setLocked(locked)
        if modelNode.GetDisplayNode() is None:
            modelNode.CreateDefaultDisplayNodes()
        if showContour:  # o Slicer carrega modelos sem o contorno nos cortes
            modelNode.GetDisplayNode().SetVisibility2D(True)
        self.objects.append(sceneObject)
        if not self.showInSlices:
            self._hideInSlices(sceneObject)
        return sceneObject

    def syncWithScene(self):
        """Inclui os modelos novos da cena (travados) e retira os que foram apagados."""
        changed = False
        for sceneObject in list(self.objects):
            if sceneObject.modelNode.GetScene() is None:
                self._forget(sceneObject)
                self._dropFromHistory(sceneObject.identifier)
                changed = True
        known = {id(sceneObject.modelNode) for sceneObject in self.objects}
        for modelNode in slicer.util.getNodesByClass("vtkMRMLModelNode"):
            if id(modelNode) not in known and isSceneObject(modelNode):
                self._register(modelNode, locked=True)
                changed = True
        if changed:
            self._refreshAll()
        return changed

    def nextColor(self):
        """Primeira cor da paleta que nenhum objeto usa; com todas em uso, recomeça a sequência."""
        used = [sceneObject.color() for sceneObject in self.objects]
        for _name, color in MINI_IMPLANT_COLORS:
            if not any(other is not None and np.allclose(other, color, atol=1e-3) for other in used):
                return color
        return MINI_IMPLANT_COLORS[len(self.objects) % len(MINI_IMPLANT_COLORS)][1]

    @undoable
    def setColor(self, sceneObject, color):
        display = sceneObject.modelNode.GetDisplayNode()
        if display is not None:
            display.SetColor(tuple(float(value) for value in color[:3]))
        self._refreshAll()

    @undoable
    def addFromFiles(self, paths):
        """Carrega arquivos na posição gravada neles. Devolve (objetos, erros).

        Objetos grandes (maxila, mandíbula, guias) entram travados, para não serem arrastados sem querer.
        """
        added, errors = [], []
        for path in paths:
            try:
                modelNode = slicer.util.loadModel(path)
            except Exception as error:
                errors.append(f"{os.path.basename(path)}: {error}")
                continue
            base = os.path.splitext(os.path.basename(path))[0]
            modelNode.SetName("")  # não conta o próprio nó ao escolher um nome livre
            modelNode.SetName(self.uniqueName(base))
            modelNode.SetAttribute(ATTR_FILE, path)
            if not isSceneObject(modelNode):
                slicer.mrmlScene.RemoveNode(modelNode)
                errors.append(f"{os.path.basename(path)}: " + _("The file does not contain a valid surface."))
                continue
            large = isLargeModel(modelNode.GetPolyData())
            if not large:  # mini-implante: ganha a próxima cor da paleta; maxila e mandíbula mantêm a sua
                color = self.nextColor()
                modelNode.GetDisplayNode().SetColor(color)
            sceneObject = self._register(modelNode, locked=large, showContour=True)
            added.append(sceneObject)
        if added:
            self.setActive(added[-1])
        return added, errors

    @undoable
    def createMiniImplant(self, length, transmucosal, diameter, voxel=GENERATOR_VOXEL):
        """Gera um mini-implante sob medida onde os três cortes se cruzam, com a cabeça para cima."""
        crossing = self.slicesCrossing()  # antes de selecionar: os cortes podem seguir o objeto novo
        color = self.nextColor()
        polyData = makeMiniImplant(length, transmucosal, diameter, voxel=voxel)
        modelNode = slicer.mrmlScene.AddNewNodeByClass(
            "vtkMRMLModelNode", self.uniqueName(miniImplantName(length, transmucosal, diameter))
        )
        modelNode.SetAndObservePolyData(polyData)
        modelNode.SetAttribute(ATTR_CUSTOM, f"{length:g} {transmucosal:g} {diameter:g}")
        modelNode.CreateDefaultDisplayNodes()
        modelNode.GetDisplayNode().SetColor(color)
        modelNode.GetDisplayNode().SetScalarVisibility(False)
        sceneObject = self._register(modelNode, locked=False, showContour=True)
        if crossing is not None:
            sceneObject.translate(crossing - sceneObject.pivotWorld())
        self.setActive(sceneObject)
        return sceneObject

    @undoable
    def resizeMiniImplant(self, sceneObject, length, transmucosal, diameter, voxel=GENERATOR_VOXEL):
        """Troca as medidas de um mini-implante gerado, mantendo a posição e a inclinação.

        Fica parado o ponto onde a rosca encontra o transmucoso (a entrada no osso): a ponta
        e a cabeça é que se deslocam ao longo do longo eixo.
        """
        old = sceneObject.customSize()
        if old is None or not sceneObject.movable():
            return False
        pivotAtCenter = np.allclose(sceneObject.pivot, sceneObject.center, atol=1e-6)
        pivotWorld = sceneObject.pivotWorld()
        matrix = sceneObject.matrix() @ translationMatrix([0.0, 0.0, old[0] - length])
        sceneObject.replaceSurface(makeMiniImplant(length, transmucosal, diameter, voxel=voxel))
        sceneObject.modelNode.SetAttribute(ATTR_CUSTOM, f"{length:g} {transmucosal:g} {diameter:g}")
        sceneObject.setMatrix(matrix)
        if pivotAtCenter:
            sceneObject.pivot = sceneObject.center
        else:
            sceneObject.setPivotWorld(pivotWorld)
        if isAutomaticName(sceneObject.name, old):
            sceneObject.modelNode.SetName("")
            sceneObject.modelNode.SetName(self.uniqueName(miniImplantName(length, transmucosal, diameter)))
        if sceneObject.showMargin:
            sceneObject.marginSurface()
        self._refreshAll()
        self._afterMove()
        return True

    @undoable
    def duplicate(self, sceneObject):
        color = self.nextColor() if not isLargeModel(sceneObject.modelNode.GetPolyData()) else None
        polyData = vtk.vtkPolyData()
        polyData.DeepCopy(sceneObject.modelNode.GetPolyData())
        modelNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLModelNode", self.uniqueName(sceneObject.name))
        modelNode.SetAndObservePolyData(polyData)
        modelNode.CreateDefaultDisplayNodes()
        original = sceneObject.modelNode.GetDisplayNode()
        if original is not None:
            modelNode.GetDisplayNode().CopyContent(original)
        if color is not None:  # a cópia ganha cor própria, para não ser confundida com o original
            modelNode.GetDisplayNode().SetColor(color)
        for attribute in (ATTR_FILE, ATTR_CUSTOM, ATTR_MARGIN, ATTR_GRID):
            value = sceneObject.modelNode.GetAttribute(attribute)
            if value:
                modelNode.SetAttribute(attribute, value)
        copy = self._register(modelNode, locked=False, showContour=True)
        copy.setMatrix(sceneObject.matrix())
        copy.pivot = sceneObject.pivot
        # A cópia surge ao lado do original para que os dois fiquem visíveis.
        sideways = sceneObject.frameMatrix()[:3, 0]
        copy.translate(sideways * max(2.0 * sceneObject.diameter, 3.0))
        self.setActive(copy)
        return copy

    def remove(self, sceneObject):
        before = self._states()
        full = self._fullState(sceneObject)
        self._delete(sceneObject)
        self._record(before, removed={sceneObject.identifier: (full, None)})

    def _delete(self, sceneObject):
        own = sceneObject.ownTransform()
        self._forget(sceneObject)
        for node in (sceneObject.modelNode, own):
            if node is not None and node.GetScene() is not None:
                slicer.mrmlScene.RemoveNode(node)
        self._refreshAll()

    def _forget(self, sceneObject):
        self.objects = [item for item in self.objects if item is not sceneObject]
        self.originalContour.pop(id(sceneObject.modelNode), None)
        self.originalVisibility2D.pop(id(sceneObject.modelNode), None)
        self.drag = self._dragBefore = None
        if self.active is sceneObject:
            self.active = None
            if self.onActiveChanged:
                self.onActiveChanged(None)

    @undoable
    def setLocked(self, sceneObject, locked):
        if locked and self.drag is not None and sceneObject is self.active:
            self._endDrag()
        sceneObject.setLocked(locked)
        if not locked:
            self._showContour(sceneObject)
        self._refreshAll()

    def _showContour(self, sceneObject):
        """Liga o contorno nos cortes (modelos abertos pelo Add Data chegam com ele desligado)."""
        display = sceneObject.modelNode.GetDisplayNode()
        if display is None:
            return
        key = id(sceneObject.modelNode)
        if key in self.originalVisibility2D:  # "Mostrar objetos nos cortes" desligado: vale quando religar
            self.originalVisibility2D[key] = True
        else:
            display.SetVisibility2D(True)

    @undoable
    def bringToSliceCenter(self, sceneObject):
        """Leva o centro do giro do objeto para o meio do corte axial."""
        point = self.sliceCenter()
        if point is None or not sceneObject.movable():
            return False
        sceneObject.translate(point - sceneObject.pivotWorld())
        self._afterMove()
        return True

    def sliceCenter(self, name="Red"):
        view = self.views2D.get(name) or next(iter(self.views2D.values()), None)
        if view is None:
            return None
        width, height, _ = view.sliceNode.GetDimensions()
        return self._worldFromXY(view, width / 2.0, height / 2.0)

    def slicesCrossing(self):
        """Ponto onde os três cortes se cruzam; sem três cortes, o meio do corte axial."""
        views = [self.views2D.get(name) for name in ("Red", "Yellow", "Green")]
        if all(view is not None for view in views):
            matrices = [slicer.util.arrayFromVTKMatrix(view.sliceNode.GetSliceToRAS()) for view in views]
            normals = np.array([matrix[:3, 2] for matrix in matrices])
            offsets = np.array([matrix[:3, 2] @ matrix[:3, 3] for matrix in matrices])
            if abs(np.linalg.det(normals)) > 0.1:  # cortes quase paralelos não têm um cruzamento útil
                return np.linalg.solve(normals, offsets)
        return self.sliceCenter()

    def resetAfterSceneClose(self):
        self.objects = []
        self.active = None
        self.handleNodes = {}
        self.handleTransform = None
        self.handleLength = None
        self.hoverHandle = None
        self.drag = None
        self.savedSliceMatrices = {}
        self.originalContour = {}
        self.originalVisibility2D = {}
        self.clearHistory()
        for view in self.views2D.values():
            self._updateOverlay(view)

    # ------------------------------------------------------------------ tomografia no 3D

    @staticmethod
    def currentVolume():
        """Tomografia aberta no corte axial (ou a primeira da cena)."""
        layoutManager = slicer.app.layoutManager()
        if layoutManager is not None and layoutManager.sliceWidget("Red") is not None:
            volumeId = layoutManager.sliceWidget("Red").mrmlSliceCompositeNode().GetBackgroundVolumeID()
            volume = slicer.mrmlScene.GetNodeByID(volumeId) if volumeId else None
            if volume is not None and volume.IsA("vtkMRMLScalarVolumeNode"):
                return volume
        return slicer.mrmlScene.GetFirstNodeByClass("vtkMRMLScalarVolumeNode")

    @staticmethod
    def volumeRenderingNode(volume, create=False):
        """Nó de exibição da renderização 3D da tomografia; cria com o preset de osso se pedido."""
        if volume is None:
            return None
        logic = slicer.modules.volumerendering.logic()
        displayNode = logic.GetFirstVolumeRenderingDisplayNode(volume)
        if displayNode is None and create:
            displayNode = logic.CreateDefaultVolumeRenderingNodes(volume)
            preset = logic.GetPresetByName(VOLUME_RENDERING_PRESET)
            if preset is not None:
                displayNode.GetVolumePropertyNode().Copy(preset)
        return displayNode

    @staticmethod
    def shiftVolumeRendering(propertyNode, offset):
        """Desloca as curvas de opacidade e cor, como a barra Shift do módulo Volume Rendering."""
        if propertyNode is None or not offset:
            return
        volumeProperty = propertyNode.GetVolumeProperty()
        wasModifying = propertyNode.StartModify()  # a vista se atualiza uma vez só no fim
        for function, size in ((volumeProperty.GetScalarOpacity(), 4), (volumeProperty.GetRGBTransferFunction(), 6)):
            count = function.GetSize()
            # Anda primeiro com a ponta para onde a curva vai, para um ponto nunca passar o vizinho.
            for index in (reversed(range(count)) if offset > 0 else range(count)):
                node = [0.0] * size
                function.GetNodeValue(index, node)
                node[0] += offset
                function.SetNodeValue(index, node)
        propertyNode.EndModify(wasModifying)

    @staticmethod
    def shiftLimit(propertyNode, volume):
        """Até onde a barra Shift vai para cada lado: o bastante para o osso sumir por completo."""
        curve = propertyNode.GetVolumeProperty().GetScalarOpacity().GetRange()
        width = curve[1] - curve[0]
        if volume is not None and volume.GetImageData() is not None:
            low, high = volume.GetImageData().GetScalarRange()
            width = max(width, high - low)
        return width

    def setVolumeRenderingVisible(self, visible):
        displayNode = self.volumeRenderingNode(self.currentVolume(), create=visible)
        if displayNode is not None:
            displayNode.SetVisibility(bool(visible))
        return displayNode

    # ------------------------------------------------------------------ planejamento

    @staticmethod
    def examFolder():
        """Pasta dos arquivos da tomografia aberta no corte axial, se der para descobrir."""
        layoutManager = slicer.app.layoutManager()
        if layoutManager is None or layoutManager.sliceWidget("Red") is None:
            return None
        volumeId = layoutManager.sliceWidget("Red").mrmlSliceCompositeNode().GetBackgroundVolumeID()
        volume = slicer.mrmlScene.GetNodeByID(volumeId) if volumeId else None
        if volume is None:
            return None
        path = None
        storage = volume.GetStorageNode()
        if storage is not None and storage.GetFileName():
            path = storage.GetFileName()
        else:
            uids = (volume.GetAttribute("DICOM.instanceUIDs") or "").split()
            database = getattr(slicer, "dicomDatabase", None)
            if uids and database is not None:
                path = database.fileForInstance(uids[0])
        if not path:
            return None
        folder = os.path.dirname(path)
        return folder if os.path.isdir(folder) else None

    @staticmethod
    def planningFolderName(now=None):
        now = now or datetime.datetime.now()
        return _("Planning {date}").format(date=f"{now:%Y-%m-%d %Hh%M}")

    def savePlanning(self, folder):
        """Grava os objetos (arquivos, posições, nomes e travas), sem a tomografia.

        Usa uma cena separada para que o arquivo não leve vistas, camadas nem a tomografia,
        e possa ser importado por cima de um exame aberto.
        """
        os.makedirs(folder, exist_ok=True)
        scene = slicer.vtkMRMLScene()
        scene.SetRootDirectory(folder)
        scene.SetURL(os.path.join(folder, planningFileName()))
        usedFiles = set()
        for sceneObject in self.objects:
            base = re.sub(r"[^\w\- ().]+", "_", sceneObject.name).strip() or _("model")
            fileBase, number = base, 2
            while fileBase.lower() in usedFiles:
                fileBase = f"{base} ({number})"
                number += 1
            usedFiles.add(fileBase.lower())

            model = scene.AddNewNodeByClass("vtkMRMLModelNode")
            model.SetName(sceneObject.name)
            model.SetAndObservePolyData(sceneObject.modelNode.GetPolyData())
            for attribute in (ATTR_LOCKED, ATTR_FILE, ATTR_PIVOT, ATTR_GRID, ATTR_MARGIN, ATTR_CUSTOM):
                value = sceneObject.modelNode.GetAttribute(attribute)
                if value is not None:
                    model.SetAttribute(attribute, value)
            display = scene.AddNewNodeByClass("vtkMRMLModelDisplayNode")
            original = sceneObject.modelNode.GetDisplayNode()
            if original is not None:
                display.CopyContent(original)
                display.SetSliceIntersectionThickness(
                    self.originalContour.get(id(sceneObject.modelNode), original.GetSliceIntersectionThickness())
                )
                display.SetVisibility2D(
                    self.originalVisibility2D.get(id(sceneObject.modelNode), original.GetVisibility2D())
                )
            model.SetAndObserveDisplayNodeID(display.GetID())

            transform = scene.AddNewNodeByClass("vtkMRMLLinearTransformNode")
            transform.SetName(_("{name} (position)").format(name=sceneObject.name))
            transform.SetAttribute(ATTR_TRANSFORM, "1")
            transform.SetMatrixTransformToParent(slicer.util.vtkMatrixFromArray(sceneObject.matrix()))
            model.SetAndObserveTransformNodeID(transform.GetID())

            modelStorage = scene.AddNewNodeByClass("vtkMRMLModelStorageNode")
            modelStorage.SetFileName(os.path.join(folder, fileBase + ".stl"))
            if not modelStorage.WriteData(model):
                raise OSError(_("Could not save {file}").format(file=fileBase + ".stl"))
            model.SetAndObserveStorageNodeID(modelStorage.GetID())

            transformStorage = scene.AddNewNodeByClass("vtkMRMLTransformStorageNode")
            transformStorage.SetFileName(os.path.join(folder, _("{name} (position)").format(name=fileBase) + ".h5"))
            if not transformStorage.WriteData(transform):
                raise OSError(_("Could not save the position of {name}").format(name=fileBase))
            transform.SetAndObserveStorageNodeID(transformStorage.GetID())

        if not scene.Commit():
            raise OSError(_("Could not save {file}").format(file=planningFileName()))
        return os.path.join(folder, planningFileName())

    # ------------------------------------------------------------------ estado

    def setActive(self, sceneObject):
        changed = sceneObject is not self.active
        self.active = sceneObject
        self._refreshAll()
        if changed:
            if sceneObject is not None:
                self._syncSlices()
            if self.onActiveChanged:
                self.onActiveChanged(sceneObject)

    def setAdjustEnabled(self, enabled):
        self.adjustEnabled = bool(enabled)
        self._refreshAll()

    def setShowInSlices(self, show):
        self.showInSlices = bool(show)
        for sceneObject in self.objects:
            if show:
                self._restoreInSlices(sceneObject)
            else:
                self._hideInSlices(sceneObject)
        self._refreshAll()

    def setVisible3D(self, sceneObject, visible):
        """Olho "3D" da lista: mostra ou esconde o objeto na vista 3D."""
        display = sceneObject.modelNode.GetDisplayNode()
        if display is None:
            return
        display.SetVisibility3D(bool(visible))
        if visible:
            display.SetVisibility(True)
        self._refreshAll()

    def setVisibleInSlices(self, sceneObject, visible):
        """Olho "Cortes" da lista: mostra ou esconde o contorno do objeto nos cortes."""
        display = sceneObject.modelNode.GetDisplayNode()
        if display is None:
            return
        key = id(sceneObject.modelNode)
        if key in self.originalVisibility2D:  # "Mostrar objetos nos cortes" desligado: vale quando religar
            self.originalVisibility2D[key] = bool(visible)
        else:
            display.SetVisibility2D(bool(visible))
        if visible:
            display.SetVisibility(True)
        self._refreshAll()

    def setShowMargin(self, sceneObject, show):
        """Olho "Margem" da lista: faixa de segurança em volta do objeto nos cortes."""
        sceneObject.setShowMargin(show)
        if show:
            sceneObject.marginSurface()  # calcula agora (leva alguns segundos), não no meio de um arraste
        self._refreshAll()

    def wantsInSlices(self, sceneObject):
        """Estado do olho "Cortes", mesmo com "Mostrar objetos nos cortes" desligado."""
        display = sceneObject.modelNode.GetDisplayNode()
        if display is None:
            return False
        key = id(sceneObject.modelNode)
        if key in self.originalVisibility2D:
            return bool(display.GetVisibility()) and bool(self.originalVisibility2D[key])
        return sceneObject.visibleInSlices()

    def _hideInSlices(self, sceneObject):
        display = sceneObject.modelNode.GetDisplayNode()
        key = id(sceneObject.modelNode)
        if display is not None and key not in self.originalVisibility2D:
            self.originalVisibility2D[key] = display.GetVisibility2D()
            display.SetVisibility2D(False)

    def _restoreInSlices(self, sceneObject):
        display = sceneObject.modelNode.GetDisplayNode()
        original = self.originalVisibility2D.pop(id(sceneObject.modelNode), None)
        if display is not None and original is not None:
            display.SetVisibility2D(original)

    def setSlicesMode(self, mode):
        if mode == self.slicesMode:
            return
        if self.slicesMode == SLICES_ALIGN:
            self._restoreSliceOrientations()
        self.slicesMode = mode
        if mode == SLICES_ALIGN:
            self._saveSliceOrientations()
        self._syncSlices()
        self._refreshAll()

    @undoable
    def resetGrid(self, sceneObject):
        """Devolve a grade ao meio e à inclinação do objeto."""
        sceneObject.resetGrid()
        self._afterMove()

    # ------------------------------------------------------------------ cortes

    def _syncSlices(self):
        if self.active is None or self.slicesMode == SLICES_STILL:
            return
        pivot = self.active.pivotWorld()
        if self.slicesMode == SLICES_FOLLOW:
            for view in self.views2D.values():
                view.sliceNode.JumpSliceByOffsetting(*pivot.tolist())
        elif self.slicesMode == SLICES_ALIGN:
            self._alignSlices(self.active)

    def _alignSlices(self, sceneObject):
        frame = sceneObject.frameMatrix()
        x, z = frame[:3, 0], frame[:3, 2]
        if z[2] < 0:  # mantém o longo eixo apontando para cima na tela
            z = -z
        y = np.cross(z, x)
        orientations = {"Red": (x, y, z), "Yellow": (y, z, x), "Green": (-x, z, y)}
        for name, (transverse, up, normal) in orientations.items():
            view = self.views2D.get(name)
            if view is None:
                continue
            matrix = np.eye(4)
            matrix[:3, 0], matrix[:3, 1], matrix[:3, 2] = transverse, up, normal
            matrix[:3, 3] = frame[:3, 3]
            slicer.util.updateVTKMatrixFromArray(view.sliceNode.GetSliceToRAS(), matrix)
            view.sliceNode.UpdateMatrices()

    def _saveSliceOrientations(self):
        self.savedSliceMatrices = {
            name: slicer.util.arrayFromVTKMatrix(view.sliceNode.GetSliceToRAS())
            for name, view in self.views2D.items()
        }

    def _restoreSliceOrientations(self):
        for name, matrix in self.savedSliceMatrices.items():
            view = self.views2D.get(name)
            if view is not None:
                slicer.util.updateVTKMatrixFromArray(view.sliceNode.GetSliceToRAS(), matrix)
                view.sliceNode.UpdateMatrices()
        self.savedSliceMatrices = {}

    # ------------------------------------------------------------------ aparência

    def _refreshAll(self):
        self._updateActiveContour()
        self._updateHandles()
        for view in self.views2D.values():
            self._updateOverlay(view)

    def _updateActiveContour(self):
        """Engrossa o contorno do selecionado nos cortes e devolve a espessura dos demais."""
        for sceneObject in self.objects:
            display = sceneObject.modelNode.GetDisplayNode()
            if display is None:
                continue
            key = id(sceneObject.modelNode)
            if sceneObject is self.active:
                if key not in self.originalContour:
                    self.originalContour[key] = display.GetSliceIntersectionThickness()
                display.SetSliceIntersectionThickness(self.originalContour[key] + ACTIVE_CONTOUR_EXTRA)
            elif key in self.originalContour:
                display.SetSliceIntersectionThickness(self.originalContour.pop(key))

    def _afterMove(self, skipSliceSync=False):
        self._updateHandles()
        if not skipSliceSync:
            self._syncSlices()
        for view in self.views2D.values():
            self._updateOverlay(view)

    def _handleColor(self, key):
        if key == self.hoverHandle:
            return COLOR_HIGHLIGHT
        return AXIS_COLORS[key[1]]

    def _handleGeometry(self, key, length):
        kind, axis = key[0], key[1]
        directions = np.eye(3)
        if kind == "rotate":
            torus = vtk.vtkParametricTorus()
            torus.SetRingRadius(RING_RADIUS * length)
            torus.SetCrossSectionRadius(0.018 * HANDLE_SCALE * length)
            source = vtk.vtkParametricFunctionSource()
            source.SetParametricFunction(torus)
            source.SetUResolution(96)
            source.SetVResolution(12)
            transform = vtk.vtkTransform()
            if axis == 0:
                transform.RotateY(90)
            elif axis == 1:
                transform.RotateX(-90)
            filterNode = vtk.vtkTransformPolyDataFilter()
            filterNode.SetTransform(transform)
            filterNode.SetInputConnection(source.GetOutputPort())
            filterNode.Update()
            return filterNode.GetOutput()
        if kind == "line":
            line = vtk.vtkLineSource()
            line.SetPoint1((-directions[axis] * AXIS_LINE_LENGTH * length).tolist())
            line.SetPoint2((directions[axis] * AXIS_LINE_LENGTH * length).tolist())
            tube = vtk.vtkTubeFilter()
            tube.SetInputConnection(line.GetOutputPort())
            tube.SetRadius(0.012 * HANDLE_SCALE * length)
            tube.SetNumberOfSides(12)
            tube.Update()
            return tube.GetOutput()
        sign = key[2]
        cone = vtk.vtkConeSource()
        cone.SetResolution(24)
        cone.SetHeight(0.24 * HANDLE_SCALE * length)
        cone.SetRadius(0.09 * HANDLE_SCALE * length)
        cone.SetCenter((directions[axis] * sign * MOVE_ARROW_POSITION * length).tolist())
        cone.SetDirection((directions[axis] * sign).tolist())
        cone.Update()
        return cone.GetOutput()

    def _ensureHandleNodes(self):
        if self.handleTransform is None or self.handleTransform.GetScene() is None:
            self.handleTransform = slicer.mrmlScene.AddNewNodeByClass(
                "vtkMRMLLinearTransformNode", _("TAD Positioner handles")
            )
            self.handleTransform.SetHideFromEditors(True)
            self.handleTransform.SetSaveWithScene(False)
            self.handleNodes = {}
        if self.handleNodes:
            return
        keys = []
        for axis in range(3):
            keys.append(("line", axis))
            keys.append(("rotate", axis))
            for sign in (1, -1):
                keys.append(("move", axis, sign))
        for key in keys:
            node = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLModelNode", _("TAD Positioner handle"))
            node.SetHideFromEditors(True)
            node.SetSaveWithScene(False)
            node.SetSelectable(False)
            node.CreateDefaultDisplayNodes()
            display = node.GetDisplayNode()
            display.SetHideFromEditors(True)
            display.SetSaveWithScene(False)
            display.SetVisibility2D(False)
            node.SetAndObserveTransformNodeID(self.handleTransform.GetID())
            self.handleNodes[key] = node
        self.handleLength = None

    def _updateHandles(self):
        show = self.adjustEnabled and self._activeMovable3D()
        if not show and not self.handleNodes:
            return
        self._ensureHandleNodes()
        if show:
            length = self.active.length
            if length != self.handleLength:
                for key, node in self.handleNodes.items():
                    node.SetAndObservePolyData(self._handleGeometry(key, length))
                self.handleLength = length
            self.handleTransform.SetMatrixTransformToParent(
                slicer.util.vtkMatrixFromArray(self.active.frameMatrix(grid=True))
            )
        for key, node in self.handleNodes.items():
            display = node.GetDisplayNode()
            display.SetColor(self._handleColor(key))
            display.SetVisibility3D(show)
            display.SetVisibility(show)
        if self.onGridChanged:
            self.onGridChanged()

    # ------------------------------------------------------------------ desenho nos cortes

    @staticmethod
    def _xyFromWorld(view, point):
        inverse = np.linalg.inv(slicer.util.arrayFromVTKMatrix(view.sliceNode.GetXYToRAS()))
        return transformPoint(inverse, point)[:2]

    @staticmethod
    def _worldFromXY(view, x, y):
        return transformPoint(slicer.util.arrayFromVTKMatrix(view.sliceNode.GetXYToRAS()), [x, y, 0.0])

    @staticmethod
    def _sliceDistance(view, point):
        sliceToRAS = slicer.util.arrayFromVTKMatrix(view.sliceNode.GetSliceToRAS())
        return abs(sliceToRAS[:3, 2] @ (np.asarray(point) - sliceToRAS[:3, 3]))

    def _ringRadiusPixels(self, view, sceneObject):
        xyToRAS = slicer.util.arrayFromVTKMatrix(view.sliceNode.GetXYToRAS())
        millimetersPerPixel = np.linalg.norm(xyToRAS[:3, 0])
        ratio = devicePixelRatio(view.view)
        return max(24.0 * ratio, SLICE_RING_RADIUS * sceneObject.length / millimetersPerPixel)

    @staticmethod
    def _setCircle(polyData, center, radius, segments=72):
        points = vtk.vtkPoints()
        lines = vtk.vtkCellArray()
        lines.InsertNextCell(segments + 1)
        for index in range(segments + 1):
            angle = 2.0 * math.pi * index / segments
            if index < segments:
                points.InsertNextPoint(center[0] + radius * math.cos(angle), center[1] + radius * math.sin(angle), 0)
            lines.InsertCellPoint(index % segments)
        polyData.SetPoints(points)
        polyData.SetLines(lines)
        polyData.SetPolys(vtk.vtkCellArray())
        polyData.Modified()

    @staticmethod
    def _setDiscs(polyData, centers, radius, segments=24):
        points = vtk.vtkPoints()
        polygons = vtk.vtkCellArray()
        for center in centers:
            polygons.InsertNextCell(segments)
            for index in range(segments):
                angle = 2.0 * math.pi * index / segments
                pointId = points.InsertNextPoint(
                    center[0] + radius * math.cos(angle), center[1] + radius * math.sin(angle), 0
                )
                polygons.InsertCellPoint(pointId)
        polyData.SetPoints(points)
        polyData.SetPolys(polygons)
        polyData.Modified()

    def _otherMovables(self):
        return [item for item in self.objects if item is not self.active and item.movable()]

    def _sliceLoops(self, view, polyData, modelMatrix):
        """Linhas do corte de uma superfície (em coordenadas do modelo) pelo plano da vista, em pixels."""
        sliceToRAS = slicer.util.arrayFromVTKMatrix(view.sliceNode.GetSliceToRAS())
        plane = vtk.vtkPlane()
        plane.SetOrigin(transformPoint(np.linalg.inv(modelMatrix), sliceToRAS[:3, 3]).tolist())
        plane.SetNormal((modelMatrix[:3, :3].T @ sliceToRAS[:3, 2]).tolist())
        cutter = vtk.vtkCutter()
        cutter.SetCutFunction(plane)
        cutter.SetInputData(polyData)
        toXY = vtk.vtkTransform()
        toXY.SetMatrix(slicer.util.vtkMatrixFromArray(
            np.linalg.inv(slicer.util.arrayFromVTKMatrix(view.sliceNode.GetXYToRAS())) @ modelMatrix
        ))
        transformer = vtk.vtkTransformPolyDataFilter()
        transformer.SetTransform(toXY)
        transformer.SetInputConnection(cutter.GetOutputPort())
        transformer.Update()
        return transformer.GetOutput()

    def _updateMargin(self, view):
        """Faixa transparente a SAFETY_MARGIN mm em volta dos objetos com o olho "Margem" ligado."""
        append = vtk.vtkAppendPolyData()
        count = 0
        if self.showInSlices:
            sliceToRAS = slicer.util.arrayFromVTKMatrix(view.sliceNode.GetSliceToRAS())
            for sceneObject in self.objects:
                if not sceneObject.showMargin or not sceneObject.visibleInSlices():
                    continue
                reach = 0.5 * math.sqrt(sceneObject.length ** 2 + 2 * sceneObject.diameter ** 2) + SAFETY_MARGIN
                if self._sliceDistance(view, sceneObject.centerWorld()) > reach:
                    continue
                matrix = sceneObject.matrix()
                outer = self._sliceLoops(view, sceneObject.marginSurface(), matrix)
                if outer.GetNumberOfCells() == 0:
                    continue
                inner = self._sliceLoops(view, sceneObject.modelNode.GetPolyData(), matrix)
                lines = vtk.vtkAppendPolyData()
                lines.AddInputData(outer)
                lines.AddInputData(inner)  # o próprio objeto fica vazado: a faixa é só em volta
                lines.Update()
                flat = vtk.vtkPolyData()
                flat.DeepCopy(lines.GetOutput())
                points = vtk_np.vtk_to_numpy(flat.GetPoints().GetData())
                points[:, 2] = 0.0
                flat.GetPoints().Modified()
                fill = vtk.vtkContourTriangulator()
                fill.SetInputData(flat)
                fill.Update()
                append.AddInputData(fill.GetOutput())
                count += 1
        polyData = view.margin.GetMapper().GetInput()
        if count:
            append.Update()
            polyData.DeepCopy(append.GetOutput())
        else:
            polyData.Initialize()
        polyData.Modified()
        view.margin.SetVisibility(count > 0)

    def _updateOverlay(self, view):
        self._updateMargin(view)
        visible = self.adjustEnabled and self.showInSlices
        ratio = devicePixelRatio(view.view)
        showActive = False
        if visible and self._activeMovable2D():
            pivot = self.active.pivotWorld()
            showActive = self._sliceDistance(view, pivot) <= self.active.length
        view.circle.SetVisibility(showActive)
        view.point.SetVisibility(showActive)
        if showActive:
            xy = self._xyFromWorld(view, pivot)
            self._setCircle(view.circle.GetMapper().GetInput(), xy, self._ringRadiusPixels(view, self.active))
            self._setDiscs(view.point.GetMapper().GetInput(), [xy], 6.0 * ratio)
            view.circle.GetProperty().SetLineWidth((3.5 if view.hover == "ring" else 2.0) * ratio)
            view.circle.GetProperty().SetColor(COLOR_HIGHLIGHT if view.hover == "ring" else COLOR_RING_2D)
            view.point.GetProperty().SetColor(COLOR_HIGHLIGHT if view.hover == "point" else COLOR_ACTIVE_2D)

        others = []
        if visible:
            for sceneObject in self._otherMovables():
                if not sceneObject.visibleInSlices():
                    continue
                point = sceneObject.pivotWorld()
                if self._sliceDistance(view, point) <= sceneObject.length:
                    others.append(self._xyFromWorld(view, point))
        view.others.SetVisibility(bool(others))
        if others:
            self._setDiscs(view.others.GetMapper().GetInput(), others, 5.0 * ratio)
        view.view.scheduleRender()

    # ------------------------------------------------------------------ vistas e eventos

    def setupViews(self):
        """Liga os eventos de mouse a todas as vistas abertas (chamado a cada troca de layout)."""
        layoutManager = slicer.app.layoutManager()
        if layoutManager is None:
            return
        for name in layoutManager.sliceViewNames():
            if name in self.views2D:
                continue
            view = View2D(name, layoutManager.sliceWidget(name))
            self._observeInteractor(view, self._on2DEvent)
            view.sliceTag = view.sliceNode.AddObserver(
                vtk.vtkCommand.ModifiedEvent, lambda caller, event, v=view: self._updateOverlay(v)
            )
            self.views2D[name] = view
            self._updateOverlay(view)
        for index in range(layoutManager.threeDViewCount):
            if index in self.views3D:
                continue
            view = View3D(layoutManager.threeDWidget(index))
            self._observeInteractor(view, self._on3DEvent)
            self.views3D[index] = view

    def _observeInteractor(self, view, handler):
        # Prioridade alta: o módulo decide antes do Slicer se o clique é dele.
        events = {
            "press": vtk.vtkCommand.LeftButtonPressEvent,
            "move": vtk.vtkCommand.MouseMoveEvent,
            "release": vtk.vtkCommand.LeftButtonReleaseEvent,
            "leave": vtk.vtkCommand.LeaveEvent,
        }
        for name, event in events.items():
            view.tags[name] = view.interactor.AddObserver(
                event, lambda caller, eventName, n=name, v=view: handler(v, n), 10.0
            )

    def cleanup(self):
        for view in self.views2D.values():
            for tag in view.tags.values():
                view.interactor.RemoveObserver(tag)
            view.sliceNode.RemoveObserver(view.sliceTag)
            for actor in view.actors():
                view.renderer.RemoveActor2D(actor)
            view.view.scheduleRender()
        for view in self.views3D.values():
            for tag in view.tags.values():
                view.interactor.RemoveObserver(tag)
        self.views2D = {}
        self.views3D = {}

    @staticmethod
    def _consume(view, name):
        view.interactor.GetCommand(view.tags[name]).SetAbortFlag(1)

    @staticmethod
    def _controlsAvailable():
        # Só a colocação de pontos (medidas) tem prioridade; no modo de brilho e contraste os
        # controles continuam funcionando, e o Slicer age apenas fora deles.
        node = slicer.app.applicationLogic().GetInteractionNode()
        return node.GetCurrentInteractionMode() != node.Place

    def _swallow(self, view, name):
        """Consome um clique inteiro para que o Slicer não reaja a ele."""
        if name == "press":
            self.swallowInteractor = view.interactor
            self._consume(view, name)
            return True
        if self.swallowInteractor is view.interactor:
            self._consume(view, name)
            if name == "release":
                self.swallowInteractor = None
            return True
        return False

    def _dragStep(self, view, x, y):
        factor = SLOW_FACTOR if view.interactor.GetAltKey() else 1.0
        lastX, lastY = self.drag["last"]
        self.drag["last"] = (x, y)
        return (x - lastX) * factor, (y - lastY) * factor

    def _activeMovable(self):
        return self.active is not None and self.active.movable()

    def _activeMovable2D(self):
        return self._activeMovable() and self.active.visibleInSlices()

    def _activeMovable3D(self):
        return self._activeMovable() and self.active.visible3D()

    @staticmethod
    def _millimetersPerPixel(view):
        return np.linalg.norm(slicer.util.arrayFromVTKMatrix(view.sliceNode.GetXYToRAS())[:3, 0])

    # ------------------------------------------------------------------ cortes: mouse

    def _hit2D(self, view, x, y):
        if not self._activeMovable2D():
            return None
        pivot = self.active.pivotWorld()
        if self._sliceDistance(view, pivot) > self.active.length:
            return None
        ratio = devicePixelRatio(view.view)
        distance = np.linalg.norm(np.array([x, y]) - self._xyFromWorld(view, pivot))
        if distance <= 10.0 * ratio:
            return "point"
        if abs(distance - self._ringRadiusPixels(view, self.active)) <= 8.0 * ratio:
            return "ring"
        # O próprio corpo (dentro do contorno ou bem perto dele) também arrasta no plano do corte.
        world = self._worldFromXY(view, x, y)
        if self.active.distanceToSurface(world) <= 4.0 * ratio * self._millimetersPerPixel(view):
            return "body"
        return None

    def _otherAt2D(self, view, x, y):
        """Outro objeto destravado sob o mouse em um corte (pelo ponto central ou pelo contorno)."""
        ratio = devicePixelRatio(view.view)
        world = self._worldFromXY(view, x, y)
        millimetersPerPixel = self._millimetersPerPixel(view)
        for sceneObject in self._otherMovables():
            if not sceneObject.visibleInSlices():
                continue
            point = sceneObject.pivotWorld()
            if self._sliceDistance(view, point) <= sceneObject.length:
                if np.linalg.norm(np.array([x, y]) - self._xyFromWorld(view, point)) <= 10.0 * ratio:
                    return sceneObject
            if sceneObject.distanceToSurface(world) <= 4.0 * ratio * millimetersPerPixel:
                return sceneObject
        return None

    def _on2DEvent(self, view, name):
        if name == "leave":
            if view.hover is not None:
                view.hover = None
                self._updateOverlay(view)
            return

        x, y = view.interactor.GetEventPosition()

        if self.swallowInteractor is view.interactor and self._swallow(view, name):
            return

        if self.drag is not None and self.drag["view"] is view:
            if name == "move":
                self._drag2D(view, x, y)
            elif name == "release":
                self._endDrag()
                self._afterMove()
            self._consume(view, name)
            return

        if not (self.adjustEnabled and self.showInSlices) or not self._controlsAvailable():
            return

        if name == "press":
            if view.interactor.GetShiftKey() and self._activeMovable():
                with self.step():
                    self.active.translate(self._worldFromXY(view, x, y) - self.active.pivotWorld())
                self._afterMove()
                self._swallow(view, name)
                return
            hit = self._hit2D(view, x, y)
            if hit:
                self._beginDrag({"view": view, "kind": hit, "last": (x, y)})
                self._consume(view, name)
                return
            other = self._otherAt2D(view, x, y)
            if other is not None:
                # Seleciona e já arrasta: clicar e puxar outro objeto o move de uma vez.
                self.setActive(other)
                self._beginDrag({"view": view, "kind": "body", "last": (x, y)})
                self._consume(view, name)
        elif name == "move":
            hover = self._hit2D(view, x, y)
            hover = hover if hover in ("point", "ring") else None
            if hover != view.hover:
                view.hover = hover
                self._updateOverlay(view)

    def _drag2D(self, view, x, y):
        if not self._activeMovable2D():
            return
        lastX, lastY = self.drag["last"]
        stepX, stepY = self._dragStep(view, x, y)
        previous = self._worldFromXY(view, lastX, lastY)
        current = self._worldFromXY(view, lastX + stepX, lastY + stepY)
        if self.drag["kind"] in ("point", "body"):
            self.active.translate(current - previous)
        else:
            pivot = self.active.pivotWorld()
            normal = slicer.util.arrayFromVTKMatrix(view.sliceNode.GetSliceToRAS())[:3, 2]
            before, after = previous - pivot, current - pivot
            angle = math.atan2(normal @ np.cross(before, after), before @ after)
            self.active.rotate(normal, angle)
        # Com os cortes alinhados, girá-los durante o arraste faria a imagem rodar sob o mouse;
        # o alinhamento é refeito ao soltar o botão.
        self._afterMove(skipSliceSync=self.slicesMode == SLICES_ALIGN)

    # ------------------------------------------------------------------ 3D: mouse

    @staticmethod
    def _project(view, point):
        renderer = view.renderer
        renderer.SetWorldPoint(float(point[0]), float(point[1]), float(point[2]), 1.0)
        renderer.WorldToDisplay()
        display = renderer.GetDisplayPoint()
        return np.array([display[0], display[1]])

    @staticmethod
    def _rayFromDisplay(view, x, y):
        renderer = view.renderer
        ends = []
        for depth in (0.0, 1.0):
            renderer.SetDisplayPoint(float(x), float(y), depth)
            renderer.DisplayToWorld()
            world = renderer.GetWorldPoint()
            ends.append(np.array(world[:3]) / world[3])
        return ends

    def _hit3D(self, view, x, y):
        """Controle sob o mouse: comparação em pixels, sem depender de acertar a geometria."""
        if not self._activeMovable3D():
            return None
        ratio = devicePixelRatio(view.view)
        mouse = np.array([x, y], dtype=float)
        frame = self.active.frameMatrix(grid=True)
        pivot = frame[:3, 3]
        length = self.active.length
        best, bestDistance = None, None

        def consider(key, distance, grab, limit):
            nonlocal best, bestDistance
            if distance <= limit * ratio and (bestDistance is None or distance < bestDistance):
                best, bestDistance = (key, grab), distance

        for axis in range(3):
            direction = frame[:3, axis]
            for sign in (1, -1):
                point = pivot + direction * sign * MOVE_ARROW_POSITION * length
                consider(("move", axis, sign), np.linalg.norm(self._project(view, point) - mouse), point, 12.0)
        for axis in range(3):
            u, v = frame[:3, (axis + 1) % 3], frame[:3, (axis + 2) % 3]
            for index in range(48):
                angle = 2.0 * math.pi * index / 48
                point = pivot + RING_RADIUS * length * (math.cos(angle) * u + math.sin(angle) * v)
                consider(("rotate", axis), np.linalg.norm(self._project(view, point) - mouse), point, 7.0)
        return best

    def _on3DEvent(self, view, name):
        if name == "leave":
            if self.hoverHandle is not None:
                self.hoverHandle = None
                self._updateHandles()
            return

        x, y = view.interactor.GetEventPosition()

        if self.swallowInteractor is view.interactor and self._swallow(view, name):
            return

        if self.drag is not None and self.drag["view"] is view:
            if name == "move":
                self._drag3D(view, x, y)
            elif name == "release":
                self._endDrag()
                self._afterMove()
            self._consume(view, name)
            return

        if not self.adjustEnabled or not self._controlsAvailable():
            return

        if name == "press":
            hit = self._hit3D(view, x, y)
            if hit:
                key, grab = hit
                self._beginDrag({"view": view, "key": key, "grab": grab, "last": (x, y)})
                self._consume(view, name)
                return
            body = self._bodyAt3D(view, x, y)
            if body is not None:
                # Clicar no corpo de um objeto destravado o seleciona e já o arrasta no plano da tela.
                sceneObject, grab = body
                if sceneObject is not self.active:
                    self.setActive(sceneObject)
                self._beginDrag({"view": view, "key": ("body",), "grab": grab, "last": (x, y)})
                self._consume(view, name)
                return
        elif name == "move":
            hit = self._hit3D(view, x, y)
            hover = hit[0] if hit else None
            if hover != self.hoverHandle:
                self.hoverHandle = hover
                self._updateHandles()

    def _bodyAt3D(self, view, x, y):
        """Objeto mais à frente sob o mouse na vista 3D, se for destravado: (objeto, ponto)."""
        start, end = self._rayFromDisplay(view, x, y)
        nearest, nearestPoint, nearestDistance = None, None, None
        for sceneObject in self.objects:
            if not sceneObject.visible3D():
                continue
            point = sceneObject.rayHit(start, end)
            if point is None:
                continue
            distance = float(np.linalg.norm(point - start))
            if nearestDistance is None or distance < nearestDistance:
                nearest, nearestPoint, nearestDistance = sceneObject, point, distance
        # Clicar na maxila travada (mesmo na frente de um mini-implante) continua girando a câmera.
        if nearest is None or not nearest.movable():
            return None
        return nearest, nearestPoint

    def _dragBody3D(self, view, x, y):
        """Move o objeto no plano paralelo à tela que passa pelo ponto agarrado."""
        lastX, lastY = self.drag["last"]
        stepX, stepY = self._dragStep(view, x, y)
        grab = self.drag["grab"]
        normal = np.array(view.renderer.GetActiveCamera().GetDirectionOfProjection())
        points = []
        for px, py in ((lastX, lastY), (lastX + stepX, lastY + stepY)):
            start, end = self._rayFromDisplay(view, px, py)
            direction = end - start
            denominator = float(direction @ normal)
            if abs(denominator) < 1e-12:
                return
            points.append(start + direction * float((grab - start) @ normal) / denominator)
        delta = points[1] - points[0]
        self.active.translate(delta)
        self.drag["grab"] = grab + delta
        self._afterMove()

    def _drag3D(self, view, x, y):
        if not self._activeMovable3D():
            return
        if self.drag["key"][0] == "body":
            self._dragBody3D(view, x, y)
            return
        step = np.array(self._dragStep(view, x, y))
        key = self.drag["key"]
        frame = self.active.frameMatrix(grid=True)
        axis = frame[:3, key[1]]
        pivot = frame[:3, 3]

        # Rejeita eixos quase apontados para a tela: ali um pixel representaria um salto enorme.
        camera = view.renderer.GetActiveCamera()
        up = np.array(camera.GetViewUp())
        pixelsPerMillimeter = np.linalg.norm(self._project(view, pivot + up) - self._project(view, pivot))
        minimumRate = 0.15 * pixelsPerMillimeter

        if key[0] == "move":
            rate = self._project(view, pivot + axis) - self._project(view, pivot)
            if np.linalg.norm(rate) < minimumRate:
                return
            millimeters = float(step @ rate / (rate @ rate))
            if view.interactor.GetShiftKey():  # Shift: move só as linhas (o centro do giro)
                self.active.setPivotWorld(pivot + axis * millimeters)
            else:
                self.active.translate(axis * millimeters)
        else:
            grab = self.drag["grab"]
            tangent = np.cross(axis, grab - pivot)
            epsilon = 0.01
            rate = (self._project(view, grab + tangent * epsilon) - self._project(view, grab)) / epsilon
            minimumAngularRate = minimumRate * np.linalg.norm(tangent)
            if np.linalg.norm(rate) < minimumAngularRate:
                return
            angle = float(step @ rate / (rate @ rate))
            if view.interactor.GetShiftKey():  # Shift: gira só a grade
                self.active.rotateGrid(axis, angle)
            else:
                self.active.rotate(axis, angle)
            self.drag["grab"] = transformPoint(
                translationMatrix(pivot) @ rotationMatrix(axis, angle) @ translationMatrix(-pivot), grab
            )
        self._afterMove()


COLUMN_NAME, COLUMN_COLOR, COLUMN_3D, COLUMN_SLICES, COLUMN_MARGIN, COLUMN_LOCKED = range(6)
SLICER_RULER_ICON = ":/Icons/MarkupsLineMouseModePlaceAdd.png"


def colorSwatch(color, size=16):
    """Quadradinho arredondado na cor do objeto, com borda escura para aparecer em qualquer tema."""
    scale = 3
    pixmap = qt.QPixmap(size * scale, size * scale)
    pixmap.fill(qt.QColor(0, 0, 0, 0))
    painter = qt.QPainter()
    painter.begin(pixmap)
    painter.setRenderHint(qt.QPainter.Antialiasing)
    pen = qt.QPen(qt.QColor(0, 0, 0, 110))
    pen.setWidthF(scale)
    painter.setPen(pen)
    painter.setBrush(qt.QBrush(qt.QColor.fromRgbF(*[min(max(value, 0.0), 1.0) for value in color[:3]])))
    margin = 1.5 * scale
    painter.drawRoundedRect(qt.QRectF(margin, margin, size * scale - 2 * margin, size * scale - 2 * margin),
                            3 * scale, 3 * scale)
    painter.end()
    return qt.QIcon(pixmap)


def rulerIcon(color, size=44):
    """Régua inclinada, desenhada na cor do texto (tema claro ou escuro)."""
    pixmap = qt.QPixmap(size, size)
    pixmap.fill(qt.QColor(0, 0, 0, 0))
    painter = qt.QPainter()
    painter.begin(pixmap)
    painter.setRenderHint(qt.QPainter.Antialiasing)
    painter.translate(size / 2.0, size / 2.0)
    painter.rotate(-45)
    pen = qt.QPen(color)
    pen.setWidthF(size / 16.0)
    painter.setPen(pen)
    half, height = size * 0.56, size * 0.32
    painter.drawRect(qt.QRectF(-half, -height / 2, 2 * half, height))
    for index in range(1, 8):
        x = -half + 2 * half * index / 8
        mark = height * (0.55 if index % 2 == 0 else 0.32)
        painter.drawLine(qt.QPointF(x, -height / 2), qt.QPointF(x, -height / 2 + mark))
    painter.end()
    return qt.QIcon(pixmap)


def historyIcon(color, forward=False, size=44):
    """Seta curva de desfazer (para a esquerda) ou refazer (para a direita)."""
    pixmap = qt.QPixmap(size, size)
    pixmap.fill(qt.QColor(0, 0, 0, 0))
    painter = qt.QPainter()
    painter.begin(pixmap)
    painter.setRenderHint(qt.QPainter.Antialiasing)
    if forward:
        painter.translate(size, 0)
        painter.scale(-1, 1)
    pen = qt.QPen(color)
    pen.setWidthF(size / 11.0)
    pen.setCapStyle(qt.Qt.RoundCap)
    pen.setJoinStyle(qt.Qt.RoundJoin)
    painter.setPen(pen)

    def line(x1, y1, x2, y2):
        painter.drawLine(qt.QPointF(x1 * size, y1 * size), qt.QPointF(x2 * size, y2 * size))

    line(0.14, 0.36, 0.62, 0.36)
    line(0.14, 0.36, 0.32, 0.18)
    line(0.14, 0.36, 0.32, 0.54)
    painter.drawArc(qt.QRectF(0.40 * size, 0.36 * size, 0.44 * size, 0.44 * size), 90 * 16, -180 * 16)
    line(0.62, 0.80, 0.36, 0.80)
    painter.end()
    return qt.QIcon(pixmap)


# Desenho da janela "Criar mini-implante": tamanho em pontos e escala normal (pixels por mm).
DRAWING_WIDTH, DRAWING_HEIGHT = 250, 400
DRAWING_SCALE = 23.0
DRAWING_VOXEL = 0.05
DRAWING_HIGHLIGHT = (0.16, 0.50, 0.95)
PART_LENGTH, PART_TRANSMUCOSAL, PART_DIAMETER = range(3)


def miniImplantPicture(length, transmucosal, diameter, part=None, voxel=DRAWING_VOXEL):
    """Vista de lado do mini-implante, feita da mesma função que gera o modelo 3D.

    Devolve uma imagem RGBA (linhas de cima para baixo), com `voxel` mm por pixel e a parte
    medida (rosca ou transmucoso) colorida.
    """
    half = HEAD_FLANGE_RADIUS + 0.1
    across = np.arange(-half, half + voxel / 2, voxel)
    heights = np.arange(voxel / 2, length + transmucosal + HEAD_HEIGHT, voxel)[::-1]
    # Olha ao longo de x (a direção da fenda): guarda a profundidade do primeiro ponto dentro da peça.
    z, y, x = np.meshgrid(heights, across, across, indexing="ij")
    field = _miniImplantField(x, y, z, length, transmucosal, diameter)
    inside = field < 0
    covered = inside.any(axis=2)
    first = inside.argmax(axis=2)
    rows, columns = np.indices(first.shape)
    here = field[rows, columns, first]
    before = field[rows, columns, np.maximum(first - 1, 0)]
    fraction = np.where(first > 0, here / np.where(before - here > 1e-9, here - before, -1.0), 0.0)
    depth = (first - np.clip(fraction, 0.0, 1.0)) * voxel
    depth = np.where(covered, depth, 2 * half)
    slopeZ, slopeY = np.gradient(depth, voxel)
    normal = np.stack([slopeY, -slopeZ, np.ones_like(depth)], axis=-1)
    normal /= np.linalg.norm(normal, axis=-1, keepdims=True)
    light = np.array([-0.45, 0.55, 0.70])
    light /= np.linalg.norm(light)
    shade = 0.45 + 0.55 * np.clip(normal @ light, 0.0, 1.0)
    color = np.ones(first.shape + (3,)) * np.array([0.80, 0.82, 0.86])
    if part in (PART_LENGTH, PART_DIAMETER):
        color[heights < length] = DRAWING_HIGHLIGHT
    elif part == PART_TRANSMUCOSAL:
        color[(heights >= length) & (heights < length + transmucosal)] = DRAWING_HIGHLIGHT
    image = np.zeros(first.shape + (4,), dtype=np.uint8)
    image[..., :3] = np.clip(color * shade[..., None] * 255, 0, 255)
    image[..., 3] = covered * 255
    return image


def pixmapFromArray(image):
    """QPixmap a partir de uma imagem RGBA (linhas de cima para baixo)."""
    height, width = image.shape[:2]
    data = vtk.vtkImageData()
    data.SetDimensions(width, height, 1)
    data.GetPointData().SetScalars(vtk_np.numpy_to_vtk(np.ascontiguousarray(image[::-1]).reshape(-1, 4), deep=True))
    writer = vtk.vtkPNGWriter()
    writer.SetInputData(data)
    writer.WriteToMemoryOn()
    writer.Write()
    pixmap = qt.QPixmap()
    pixmap.loadFromData(qt.QByteArray(vtk_np.vtk_to_numpy(writer.GetResult()).tobytes()))
    return pixmap


def miniImplantDrawing(length, transmucosal, diameter, part, textColor, ratio=2.0):
    """Mini-implante de lado com as três cotas; a medida `part` aparece em destaque."""
    total = length + transmucosal + HEAD_HEIGHT
    top, bottom = 10.0, 58.0
    scale = min(DRAWING_SCALE, (DRAWING_HEIGHT - top - bottom) / total)
    center = 2.2 * DRAWING_SCALE
    tip = top + total * scale
    threadTop = tip - length * scale
    transmucosalTop = threadTop - transmucosal * scale

    pixmap = qt.QPixmap(int(DRAWING_WIDTH * ratio), int(DRAWING_HEIGHT * ratio))
    pixmap.setDevicePixelRatio(ratio)
    pixmap.fill(qt.QColor(0, 0, 0, 0))
    painter = qt.QPainter()
    painter.begin(pixmap)
    painter.setRenderHint(qt.QPainter.Antialiasing)
    painter.setRenderHint(qt.QPainter.SmoothPixmapTransform)

    picture = pixmapFromArray(miniImplantPicture(length, transmucosal, diameter, part))
    width = picture.width() * DRAWING_VOXEL * scale
    painter.drawPixmap(
        qt.QRectF(center - width / 2, top, width, total * scale),
        picture,
        qt.QRectF(0, 0, picture.width(), picture.height()),
    )

    highlight = qt.QColor.fromRgbF(*DRAWING_HIGHLIGHT)

    def line(x1, y1, x2, y2):
        painter.drawLine(qt.QPointF(x1, y1), qt.QPointF(x2, y2))

    def style(which):
        pen = qt.QPen(highlight if which == part else textColor)
        pen.setWidthF(2.0 if which == part else 1.0)
        painter.setPen(pen)
        font = qt.QFont(slicer.app.font())
        font.setPixelSize(12)
        font.setBold(which == part)
        painter.setFont(font)

    def text(x, y, width, alignment, title, value):
        painter.drawText(
            qt.QRectF(x, y, width, 34), int(alignment), f"{title}\n{formatMeasure(value)} mm"
        )

    edge = center + HEAD_FLANGE_RADIUS * scale + 12
    left = int(qt.Qt.AlignLeft) | int(qt.Qt.AlignVCenter)
    for which, upper, lower, title, value in (
        (PART_TRANSMUCOSAL, transmucosalTop, threadTop, _("Transmucosal height"), transmucosal),
        (PART_LENGTH, threadTop, tip, _("Thread length"), length),
    ):
        style(which)
        line(edge - 5, upper, edge + 5, upper)
        line(edge - 5, lower, edge + 5, lower)
        line(edge, upper, edge, lower)
        text(edge + 10, (upper + lower) / 2 - 17, DRAWING_WIDTH - edge - 10, left, title, value)

    style(PART_DIAMETER)
    radius, below = diameter / 2 * scale, tip + 12
    line(center - radius, below - 5, center - radius, below + 5)
    line(center + radius, below - 5, center + radius, below + 5)
    line(center - radius, below, center + radius, below)
    text(0, below + 7, 2 * center, int(qt.Qt.AlignHCenter) | int(qt.Qt.AlignTop), _("Diameter"), diameter)
    painter.end()
    return pixmap


def eyeIcon(visible):
    """Ícone de olho do próprio Slicer (aberto ou fechado)."""
    names = (":/Icons/Small/SlicerVisible.png", ":/Icons/VisibleOn.png") if visible else (
        ":/Icons/Small/SlicerInvisible.png", ":/Icons/VisibleOff.png")
    for name in names:
        icon = qt.QIcon(name)
        if not icon.isNull() and icon.availableSizes():
            return icon
    return qt.QIcon(names[0])


class TADPositionerWidget(ScriptedLoadableModuleWidget, VTKObservationMixin):
    def __init__(self, parent=None):
        ScriptedLoadableModuleWidget.__init__(self, parent)
        VTKObservationMixin.__init__(self)
        self.logic = None
        self.measurements = []
        self.measurementCounter = 0

    def setup(self):
        ScriptedLoadableModuleWidget.setup(self)
        self.logic = TADPositionerLogic()
        self.logic.onActiveChanged = self._onLogicActiveChanged
        self.dataProbeHidden = False
        self.slicerShortcuts = []

        self._buildObjectsSection()
        self._buildAdjustSection()
        self._buildSlicesSection()
        self._buildVolumeRenderingSection()
        self._buildMeasureSection()
        self._buildPlanningSection()
        self.layout.addStretch(1)
        self.logic.onGridChanged = self._updateGridButton
        self._updateGridButton()
        self.logic.onHistoryChanged = self._updateHistoryButtons
        self._updateHistoryButtons()
        self._buildShortcuts()

        # Modelos chegam à cena antes de receberem a superfície; a sincronização espera o fim do evento.
        self.syncTimer = qt.QTimer()
        self.syncTimer.setSingleShot(True)
        self.syncTimer.setInterval(0)
        self.syncTimer.timeout.connect(self._onSceneChanged)

        slicer.app.layoutManager().layoutChanged.connect(self.logic.setupViews)
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.NodeAddedEvent, self._scheduleSync)
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.NodeRemovedEvent, self._scheduleSync)
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.EndImportEvent, self._scheduleSync)
        self.addObserver(slicer.mrmlScene, slicer.mrmlScene.StartCloseEvent, self._onSceneClose)
        self._onSceneChanged()

    def enter(self):
        self._onSceneChanged()
        self._hideDataProbe()
        self._takeShortcuts()

    def exit(self):
        self._restoreDataProbe()
        self._releaseShortcuts()

    def _buildShortcuts(self):
        self.shortcuts = []
        mainWindow = slicer.util.mainWindow()
        if mainWindow is None:
            return
        for keys, action in (("Ctrl+Z", self._onUndo), ("Ctrl+Shift+Z", self._onRedo), ("Ctrl+Y", self._onRedo)):
            shortcut = qt.QShortcut(mainWindow)
            shortcut.setKey(qt.QKeySequence(keys))
            shortcut.setEnabled(False)
            shortcut.activated.connect(action)
            self.shortcuts.append(shortcut)

    def _takeShortcuts(self):
        """Ctrl/Cmd + Z vale para o módulo enquanto ele está aberto.

        O menu Edit do Slicer usa as mesmas teclas; com dois donos, o Qt não aciona nenhum.
        """
        if self.slicerShortcuts or not self.shortcuts:
            return
        taken = [shortcut.key.toString() for shortcut in self.shortcuts]
        for action in slicer.util.mainWindow().findChildren(qt.QAction):
            if action.shortcut.toString() in taken:
                self.slicerShortcuts.append((action, action.shortcut.toString()))
                action.setShortcut(qt.QKeySequence())
        for shortcut in self.shortcuts:
            shortcut.setEnabled(True)

    def _releaseShortcuts(self):
        for shortcut in self.shortcuts:
            shortcut.setEnabled(False)
        for action, keys in self.slicerShortcuts:
            action.setShortcut(qt.QKeySequence(keys))
        self.slicerShortcuts = []

    @staticmethod
    def _dataProbe():
        mainWindow = slicer.util.mainWindow()
        return slicer.util.findChild(mainWindow, "DataProbeCollapsibleWidget") if mainWindow is not None else None

    def _hideDataProbe(self):
        """Esconde o "Data Probe" do Slicer enquanto o módulo está aberto, para sobrar espaço no painel."""
        try:
            probe = self._dataProbe()
        except RuntimeError:  # Slicer sem o Data Probe
            return
        if probe is not None and not probe.isHidden():
            probe.setVisible(False)
            self.dataProbeHidden = True

    def _restoreDataProbe(self):
        if self.dataProbeHidden:
            self.dataProbeHidden = False
            self._dataProbe().setVisible(True)

    def cleanup(self):
        self._restoreDataProbe()
        self._releaseShortcuts()
        for shortcut in self.shortcuts:
            shortcut.deleteLater()
        self.shortcuts = []
        self.removeObservers()
        if self.logic is not None:
            slicer.app.layoutManager().layoutChanged.disconnect(self.logic.setupViews)
            self.logic.cleanup()

    @staticmethod
    def _section(title):
        section = ctk.ctkCollapsibleButton()
        section.text = title
        return section, qt.QVBoxLayout(section)

    def _buildObjectsSection(self):
        section, layout = self._section(_("Models"))
        self.layout.addWidget(section)

        row = qt.QHBoxLayout()
        self.addButton = qt.QPushButton(_("Add STL..."))
        self.addButton.toolTip = _("Accepts STL, PLY and OBJ. The model is placed at the position saved in the file.")
        self.addButton.clicked.connect(self._onAdd)
        row.addWidget(self.addButton)
        self.createButton = qt.QPushButton(_("Create mini-implant..."))
        self.createButton.toolTip = _(
            "Generates a mini-implant with the chosen thread length, transmucosal height and diameter "
            "(own design, estimated shape; not a commercial product)."
        )
        self.createButton.clicked.connect(self._onCreate)
        row.addWidget(self.createButton)
        layout.addLayout(row)

        self.tree = qt.QTreeWidget()
        self.tree.setColumnCount(6)
        self.tree.setHeaderLabels([_("Model"), _("Color"), _("3D"), _("Slices"), _("Margin"), _("Locked")])
        self.tree.headerItem().setToolTip(COLUMN_COLOR, _("Color of the model in the 3D view and in the slices"))
        self.tree.headerItem().setToolTip(COLUMN_3D, _("Show or hide the model in the 3D view"))
        self.tree.headerItem().setToolTip(COLUMN_SLICES, _("Show or hide the model outline in the slice views"))
        self.tree.headerItem().setToolTip(
            COLUMN_MARGIN, _("Safety margin: a transparent band {distance} mm around the model in the slice views").format(
                distance=formatMeasure(SAFETY_MARGIN))
        )
        self.tree.setRootIsDecorated(False)
        self.tree.setMinimumHeight(110)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(COLUMN_NAME, qt.QHeaderView.Stretch)
        for column in (COLUMN_COLOR, COLUMN_3D, COLUMN_SLICES, COLUMN_MARGIN, COLUMN_LOCKED):
            self.tree.header().setSectionResizeMode(column, qt.QHeaderView.ResizeToContents)
        self.tree.currentItemChanged.connect(self._onCurrentItemChanged)
        self.tree.itemChanged.connect(self._onItemChanged)
        self.tree.itemClicked.connect(self._onItemClicked)
        layout.addWidget(self.tree)

        self.centerButton = qt.QPushButton(_("Bring to slice center"))
        self.centerButton.toolTip = _("Moves the selected model to the center of the axial slice.")
        self.centerButton.clicked.connect(self._onBringToCenter)

        def historyButton(forward, toolTip, keys, action):
            button = qt.QToolButton()
            button.setIcon(historyIcon(button.palette.color(qt.QPalette.ButtonText), forward))
            button.setIconSize(qt.QSize(18, 18))
            button.toolTip = f"{toolTip} ({qt.QKeySequence(keys).toString(qt.QKeySequence.NativeText)})"
            button.setFixedSize(28, 28)
            button.clicked.connect(action)
            return button

        self.undoButton = historyButton(False, _("Undo"), "Ctrl+Z", self._onUndo)
        self.redoButton = historyButton(True, _("Redo"), "Ctrl+Shift+Z", self._onRedo)
        row = qt.QHBoxLayout()
        row.addWidget(self.centerButton, 1)
        row.addWidget(self.undoButton)
        row.addWidget(self.redoButton)
        layout.addLayout(row)

        row = qt.QHBoxLayout()
        self.duplicateButton = qt.QPushButton(_("Duplicate"))
        self.duplicateButton.clicked.connect(self._onDuplicate)
        row.addWidget(self.duplicateButton)
        self.resizeButton = qt.QPushButton(_("Change size..."))
        self.resizeButton.toolTip = _("Changes the measurements of a mini-implant created by this module, keeping its position.")
        self.resizeButton.clicked.connect(self._onResize)
        row.addWidget(self.resizeButton)
        self.removeButton = qt.QPushButton(_("Remove"))
        self.removeButton.clicked.connect(self._onRemove)
        row.addWidget(self.removeButton)
        layout.addLayout(row)

    def _buildAdjustSection(self):
        section, layout = self._section(_("Adjustment"))
        self.layout.addWidget(section)

        self.adjustButton = qt.QPushButton(_("Adjust"))
        self.adjustButton.checkable = True
        self.adjustButton.checked = True
        self.adjustButton.toolTip = _("When off, no model moves.")
        self.adjustButton.toggled.connect(self.logic.setAdjustEnabled)

        # Só aparece quando a grade foi tirada do lugar com Shift.
        self.resetGridButton = qt.QToolButton()
        self.resetGridButton.text = "\u21ba"
        self.resetGridButton.toolTip = _("Put the lines back in the middle of the model")
        self.resetGridButton.clicked.connect(self._onResetGrid)

        self.helpButton = qt.QToolButton()
        self.helpButton.text = "?"
        self.helpButton.toolTip = _(
            "<b>3D:</b> rings rotate; arrows move the model; with Shift, rings and arrows move only the lines; "
            "dragging the model itself moves it in the screen plane.<br>"
            "<b>Slices:</b> the point or the model itself moves; the blue circle rotates; "
            "Shift + click brings the model to the point.<br>"
            "<b>Option (Mac) / Alt (Windows):</b> slower movement. Locked models do not move.<br>"
            "<b>Cmd + Z (Mac) / Ctrl + Z (Windows):</b> undo; with Shift, redo."
        )
        self.helpButton.clicked.connect(self._onHelp)

        row = qt.QHBoxLayout()
        row.addWidget(self.adjustButton, 1)
        for button in (self.resetGridButton, self.helpButton):
            button.setFixedSize(28, 28)
            row.addWidget(button)
        layout.addLayout(row)

    def _buildSlicesSection(self):
        section, layout = self._section(_("Slices"))
        self.layout.addWidget(section)


        form = qt.QFormLayout()
        self.slicesModeCombo = qt.QComboBox()
        self.slicesModeCombo.addItem(_("Stay still"), SLICES_STILL)  # o primeiro é o padrão
        self.slicesModeCombo.addItem(_("Follow the model"), SLICES_FOLLOW)
        self.slicesModeCombo.addItem(_("Align to the long axis"), SLICES_ALIGN)
        self.slicesModeCombo.currentIndexChanged.connect(self._onSlicesMode)
        form.addRow(_("Slice views should:"), self.slicesModeCombo)
        layout.addLayout(form)

    def _buildVolumeRenderingSection(self):
        section, layout = self._section(_("CT scan in 3D"))
        self.layout.addWidget(section)

        self.volumeRenderingCheck = qt.QCheckBox(_("Show the CT scan in the 3D view"))
        self.volumeRenderingCheck.toolTip = _(
            "Same as the Volume Rendering module. Shift makes the bone more or less visible."
        )
        self.volumeRenderingCheck.toggled.connect(self._onVolumeRenderingToggled)
        layout.addWidget(self.volumeRenderingCheck)

        # A lista de presets é a do módulo Volume Rendering. A barra Shift dele, fora de lá, fica com um
        # limite curto demais (o osso não some por completo); por isso a barra daqui é própria.
        self.presetWidget = slicer.qSlicerVolumeRenderingPresetComboBox()
        self.presetWidget.setMRMLScene(slicer.modules.volumerendering.logic().GetPresetsScene())
        for child in self.presetWidget.findChildren(qt.QWidget):
            if child.objectName in ("PresetOffsetSlider", "label"):
                child.hide()
        self.presetWidget.connect("currentNodeChanged(vtkMRMLNode*)", self._resetShift)
        layout.addWidget(self.presetWidget)

        self.shiftSlider = ctk.ctkDoubleSlider()
        self.shiftSlider.orientation = qt.Qt.Horizontal
        self.shiftSlider.toolTip = _("Makes the bone more or less visible.")
        self.shiftSlider.valueChanged.connect(self._onShift)
        self.shiftValue = 0.0
        row = qt.QHBoxLayout()
        row.addWidget(qt.QLabel(_("Shift:")))
        row.addWidget(self.shiftSlider, 1)
        layout.addLayout(row)

    def _refreshVolumeRendering(self):
        volume = self.logic.currentVolume()
        displayNode = self.logic.volumeRenderingNode(volume)
        wasBlocked = self.volumeRenderingCheck.blockSignals(True)
        self.volumeRenderingCheck.checked = displayNode is not None and bool(displayNode.GetVisibility())
        self.volumeRenderingCheck.blockSignals(wasBlocked)
        self.volumeRenderingCheck.enabled = volume is not None
        propertyNode = displayNode.GetVolumePropertyNode() if displayNode is not None else None
        if self.presetWidget.mrmlVolumePropertyNode() is not propertyNode:
            self.presetWidget.setMRMLVolumePropertyNode(propertyNode)
            self._resetShift()
        self.presetWidget.enabled = propertyNode is not None and self.volumeRenderingCheck.checked
        self.shiftSlider.enabled = self.presetWidget.enabled

    def _resetShift(self, _preset=None):
        """Curva nova (outro preset ou outra tomografia): a barra volta ao meio, com o limite dela."""
        curve = self.presetWidget.currentNode() or self.presetWidget.mrmlVolumePropertyNode()
        if curve is None:
            return
        limit = self.logic.shiftLimit(curve, self.logic.currentVolume())
        wasBlocked = self.shiftSlider.blockSignals(True)
        self.shiftSlider.minimum, self.shiftSlider.maximum = -limit, limit
        self.shiftSlider.singleStep, self.shiftSlider.pageStep = limit / 500.0, limit / 50.0
        self.shiftSlider.value = self.shiftValue = 0.0
        self.shiftSlider.blockSignals(wasBlocked)

    def _onShift(self, value):
        offset, self.shiftValue = value - self.shiftValue, value
        self.logic.shiftVolumeRendering(self.presetWidget.mrmlVolumePropertyNode(), offset)

    def _onVolumeRenderingToggled(self, checked):
        isNew = checked and self.logic.volumeRenderingNode(self.logic.currentVolume()) is None
        self.logic.setVolumeRenderingVisible(checked)
        self._refreshVolumeRendering()
        if isNew:
            # Mostra na caixa o preset que acabou de ser aplicado.
            preset = slicer.modules.volumerendering.logic().GetPresetByName(VOLUME_RENDERING_PRESET)
            if preset is not None:
                self.presetWidget.setCurrentNode(preset)

    def _buildMeasureSection(self):
        section, layout = self._section(_("Measurements"))
        self.layout.addWidget(section)

        self.measureButton = qt.QPushButton(_("Measure distance"))
        self.measureButton.toolTip = _("Click two points in the slices or in the 3D view.")
        icon = qt.QIcon(SLICER_RULER_ICON)  # a mesma régua da barra de medidas do Slicer
        if icon.isNull():
            icon = rulerIcon(self.measureButton.palette.color(qt.QPalette.ButtonText))
        self.measureButton.setIcon(icon)
        self.measureButton.setIconSize(qt.QSize(22, 22))
        self.measureButton.clicked.connect(self._onMeasure)
        layout.addWidget(self.measureButton)

        self.measureList = qt.QListWidget()
        self.measureList.setMaximumHeight(80)
        layout.addWidget(self.measureList)

        clear = qt.QPushButton(_("Clear measurements"))
        clear.clicked.connect(self._onClearMeasurements)
        layout.addWidget(clear)

    def _buildPlanningSection(self):
        section, layout = self._section(_("Planning"))
        self.layout.addWidget(section)

        self.saveButton = qt.QPushButton(_("Save planning..."))
        self.saveButton.toolTip = _("Saves the models, positions, names and locks, without the CT scan.")
        self.saveButton.clicked.connect(self._onSavePlanning)
        layout.addWidget(self.saveButton)

        hint = qt.QLabel(_("To resume: open the CT scan and drag the {file} file into Slicer.").format(file=planningFileName()))
        hint.wordWrap = True
        layout.addWidget(hint)

    # ------------------------------------------------------------------ painel

    def _refreshPanel(self):
        objects = self.logic.objects
        wasBlocked = self.tree.blockSignals(True)
        self.tree.clear()
        activeItem = None
        for sceneObject in objects:
            item = qt.QTreeWidgetItem([sceneObject.name, "", "", "", "", ""])
            item.setFlags(item.flags() | qt.Qt.ItemIsUserCheckable)
            item.setCheckState(COLUMN_LOCKED, qt.Qt.Checked if sceneObject.locked else qt.Qt.Unchecked)
            self._updateEyes(item, sceneObject)
            path = sceneObject.modelNode.GetAttribute(ATTR_FILE)
            if path:
                item.setToolTip(0, path)
            self.tree.addTopLevelItem(item)
            if sceneObject is self.logic.active:
                activeItem = item
        if activeItem is not None:
            self.tree.setCurrentItem(activeItem)
        self.tree.blockSignals(wasBlocked)
        self._updateButtons()

    def _updateButtons(self):
        active = self.logic.active
        self.centerButton.enabled = active is not None and active.movable()
        self.duplicateButton.enabled = active is not None
        self.resizeButton.enabled = active is not None and active.customSize() is not None and active.movable()
        self.removeButton.enabled = active is not None
        self.saveButton.enabled = bool(self.logic.objects)
        self._updateGridButton()

    def _objectForItem(self, item):
        if item is None:
            return None
        index = self.tree.indexOfTopLevelItem(item)
        if 0 <= index < len(self.logic.objects):
            return self.logic.objects[index]
        return None

    def _onLogicActiveChanged(self, _sceneObject):
        self._refreshPanel()

    def _onCurrentItemChanged(self, current, _previous=None):
        sceneObject = self._objectForItem(current)
        if sceneObject is not None and sceneObject is not self.logic.active:
            self.logic.setActive(sceneObject)
        self._updateButtons()

    def _updateEyes(self, item, sceneObject):
        states = (
            (COLUMN_3D, sceneObject.visible3D(), _("Shown in 3D (click to hide)"), _("Hidden in 3D (click to show)")),
            (COLUMN_SLICES, self.logic.wantsInSlices(sceneObject),
             _("Shown in the slices (click to hide)"), _("Hidden in the slices (click to show)")),
            (COLUMN_MARGIN, sceneObject.showMargin,
             _("Safety margin shown (click to hide)"), _("Safety margin hidden (click to show)")),
        )
        for column, on, shownText, hiddenText in states:
            item.setIcon(column, eyeIcon(on))
            item.setToolTip(column, shownText if on else hiddenText)
        color = sceneObject.color()
        if color is not None:
            item.setIcon(COLUMN_COLOR, colorSwatch(color))
            item.setToolTip(COLUMN_COLOR, _("Click to change the color"))

    def _onItemClicked(self, item, column):
        sceneObject = self._objectForItem(item)
        if sceneObject is None:
            return
        if column == COLUMN_COLOR:
            self.showColorMenu(sceneObject, item)
            return
        if column == COLUMN_3D:
            self.logic.setVisible3D(sceneObject, not sceneObject.visible3D())
        elif column == COLUMN_SLICES:
            self.logic.setVisibleInSlices(sceneObject, not self.logic.wantsInSlices(sceneObject))
        elif column == COLUMN_MARGIN:
            slicer.app.setOverrideCursor(qt.Qt.WaitCursor)
            try:
                self.logic.setShowMargin(sceneObject, not sceneObject.showMargin)
            finally:
                slicer.app.restoreOverrideCursor()
        else:
            return
        self._updateEyes(item, sceneObject)

    def showColorMenu(self, sceneObject, item=None):
        """Menu de cores do quadradinho da lista: a paleta e "Outra cor..." (seletor completo)."""
        if item is None:
            item = self.tree.topLevelItem(self.logic.objects.index(sceneObject))
        menu = qt.QMenu(self.tree)
        menu.setObjectName("ColorMenu")
        panel = qt.QWidget()
        grid = qt.QGridLayout(panel)
        grid.setContentsMargins(6, 6, 6, 6)
        grid.setSpacing(4)
        current = sceneObject.color()

        def choose(color, *_ignored):
            menu.close()
            self.logic.setColor(sceneObject, color)
            self._refreshPanel()

        names = {
            "Gray": _("Gray"), "Cyan": _("Cyan"), "Orange": _("Orange"), "Purple": _("Purple"), "Pink": _("Pink"),
            "Green": _("Green"), "Blue": _("Blue"), "Red": _("Red"), "Navy": _("Navy blue"), "Mint": _("Mint green"),
        }
        for index, (name, color) in enumerate(MINI_IMPLANT_COLORS):
            button = qt.QToolButton()
            button.setObjectName("Color" + name)
            button.setIcon(colorSwatch(color, 24))
            button.setIconSize(qt.QSize(24, 24))
            button.setAutoRaise(True)
            button.setCheckable(True)
            button.setChecked(current is not None and np.allclose(current, color, atol=1e-3))
            button.toolTip = names[name]
            button.clicked.connect(functools.partial(choose, color))
            grid.addWidget(button, index // COLOR_MENU_COLUMNS, index % COLOR_MENU_COLUMNS)

        def other(*_ignored):
            menu.close()
            start = qt.QColor.fromRgbF(*(current or (1.0, 1.0, 1.0)))
            chosen = qt.QColorDialog.getColor(start, slicer.util.mainWindow(), _("Color of “{name}”").format(
                name=sceneObject.name))
            if chosen.isValid():
                choose((chosen.redF(), chosen.greenF(), chosen.blueF()))

        otherButton = qt.QPushButton(_("Other color..."))
        otherButton.setObjectName("OtherColor")
        otherButton.clicked.connect(other)
        rows = (len(MINI_IMPLANT_COLORS) + COLOR_MENU_COLUMNS - 1) // COLOR_MENU_COLUMNS
        grid.addWidget(otherButton, rows, 0, 1, COLOR_MENU_COLUMNS)
        action = qt.QWidgetAction(menu)
        action.setDefaultWidget(panel)
        menu.addAction(action)
        rect = self.tree.visualItemRect(item)
        left = self.tree.header().sectionViewportPosition(COLUMN_COLOR)
        menu.popup(self.tree.viewport().mapToGlobal(qt.QPoint(left, rect.bottom() + 1)))
        self.colorMenu = menu
        return menu

    def clickColumn(self, sceneObject, column):
        """Mesma ação de clicar em um olho da lista."""
        self._onItemClicked(self.tree.topLevelItem(self.logic.objects.index(sceneObject)), column)

    def _onItemChanged(self, item, column):
        if column != COLUMN_LOCKED:
            return
        sceneObject = self._objectForItem(item)
        if sceneObject is None:
            return
        locked = item.checkState(COLUMN_LOCKED) == qt.Qt.Checked
        if not locked and not sceneObject.canMove():
            slicer.util.warningDisplay(
                _("“{name}” is under a non-linear transform and cannot be moved by this module.").format(
                    name=sceneObject.name
                )
            )
            wasBlocked = self.tree.blockSignals(True)
            item.setCheckState(COLUMN_LOCKED, qt.Qt.Checked)
            self.tree.blockSignals(wasBlocked)
            return
        self.logic.setLocked(sceneObject, locked)
        self._updateButtons()

    def setLocked(self, sceneObject, locked):
        """Mesma ação do quadradinho "Travado" da lista."""
        index = self.logic.objects.index(sceneObject)
        self.tree.topLevelItem(index).setCheckState(COLUMN_LOCKED, qt.Qt.Checked if locked else qt.Qt.Unchecked)

    def _onAdd(self):
        settings = slicer.app.userSettings()
        start = settings.value(SETTING_ADD_FOLDER) or ""
        paths = qt.QFileDialog.getOpenFileNames(slicer.util.mainWindow(), _("Add STL"), start, fileFilter())
        if paths:
            self.addFiles(list(paths))

    def addFiles(self, paths):
        if not paths:
            return []
        slicer.app.userSettings().setValue(SETTING_ADD_FOLDER, os.path.dirname(paths[0]))
        added, errors = self.logic.addFromFiles(paths)
        self._refreshPanel()
        if errors:
            slicer.util.errorDisplay(_("Could not open:") + "\n\n" + "\n".join(errors))
        return added

    @staticmethod
    def lastCustomSize():
        stored = slicer.app.userSettings().value(SETTING_CUSTOM)
        try:
            values = tuple(float(value) for value in str(stored).split())
        except ValueError:
            values = ()
        return values if len(values) == 3 else CUSTOM_DEFAULTS

    def _onCreate(self):
        dialog, boxes, _buttons = self.makeCreateDialog()
        if dialog.exec_() != qt.QDialog.Accepted:
            return
        self.createMiniImplant(*(box.value for box in boxes))

    def _onResize(self):
        sceneObject = self.logic.active
        if sceneObject is None or sceneObject.customSize() is None:
            return
        dialog, boxes, _buttons = self.makeCreateDialog(sceneObject.customSize(), resize=True)
        if dialog.exec_() != qt.QDialog.Accepted:
            return
        self.resizeMiniImplant(sceneObject, *(box.value for box in boxes))

    def resizeMiniImplant(self, sceneObject, length, transmucosal, diameter, voxel=GENERATOR_VOXEL):
        slicer.util.showStatusMessage(_("Generating the mini-implant..."))
        slicer.app.setOverrideCursor(qt.Qt.WaitCursor)
        slicer.app.processEvents()
        try:
            changed = self.logic.resizeMiniImplant(sceneObject, length, transmucosal, diameter, voxel=voxel)
        finally:
            slicer.app.restoreOverrideCursor()
            slicer.util.showStatusMessage("")
        self._refreshPanel()
        return changed

    def makeCreateDialog(self, values=None, resize=False):
        dialog = qt.QDialog(slicer.util.mainWindow())
        dialog.setWindowTitle(_("Change mini-implant size") if resize else _("Create mini-implant"))
        outer = qt.QVBoxLayout(dialog)
        note = qt.QLabel(_("Own design with an estimated shape, generated from the measurements below. "
                           "It is not a commercial product. "
                           "Generating it takes from 15 seconds to 1 minute, depending on the computer."))
        note.wordWrap = True
        outer.addWidget(note)
        content = qt.QHBoxLayout()
        outer.addLayout(content)
        form = qt.QFormLayout()
        content.addLayout(form)
        drawing = qt.QLabel()
        drawing.objectName = "MiniImplantDrawing"
        drawing.setFixedSize(DRAWING_WIDTH, DRAWING_HEIGHT)
        content.addWidget(drawing)
        boxes = []
        for label, (low, high), step, value in zip(
            (_("Thread length (mm):"), _("Transmucosal height (mm):"), _("Diameter (mm):")),
            (CUSTOM_LENGTH_RANGE, CUSTOM_TRANSMUCOSAL_RANGE, CUSTOM_DIAMETER_RANGE),
            (0.5, 0.5, 0.1),
            values or self.lastCustomSize(),
        ):
            box = qt.QDoubleSpinBox()
            box.setDecimals(1)
            box.setRange(low, high)
            box.setSingleStep(step)
            box.setValue(value)
            form.addRow(label, box)
            boxes.append(box)
        # Botões adicionados um a um: juntar Ok | Cancel no construtor não funciona no Python do Slicer.
        buttons = qt.QDialogButtonBox()
        okButton = buttons.addButton(qt.QDialogButtonBox.Ok)
        okButton.text = _("Apply") if resize else _("Create")
        cancelButton = buttons.addButton(qt.QDialogButtonBox.Cancel)
        cancelButton.text = _("Cancel")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        okButton.setDefault(True)
        outer.addWidget(buttons)

        state = {"part": PART_LENGTH}

        def redraw():
            color = dialog.palette.color(qt.QPalette.WindowText)
            drawing.setPixmap(miniImplantDrawing(*(box.value for box in boxes), state["part"], color))

        def select(part):
            if part != state["part"]:
                state["part"] = part
                redraw()

        def followFocus():
            for part, box in enumerate(boxes):
                if box.hasFocus():
                    select(part)

        def onValueChanged(part):
            state["part"] = part
            redraw()

        for part, box in enumerate(boxes):
            box.valueChanged.connect(lambda _value, part=part: onValueChanged(part))
        # O destaque segue a caixa em uso. O relógio é filho da janela e acaba junto com ela.
        focusTimer = qt.QTimer(dialog)
        focusTimer.setInterval(100)
        focusTimer.timeout.connect(followFocus)
        focusTimer.start()
        redraw()
        return dialog, boxes, buttons

    def createMiniImplant(self, length, transmucosal, diameter, voxel=GENERATOR_VOXEL):
        slicer.app.userSettings().setValue(SETTING_CUSTOM, f"{length:g} {transmucosal:g} {diameter:g}")
        slicer.util.showStatusMessage(_("Generating the mini-implant..."))
        slicer.app.setOverrideCursor(qt.Qt.WaitCursor)
        slicer.app.processEvents()
        try:
            sceneObject = self.logic.createMiniImplant(length, transmucosal, diameter, voxel=voxel)
        finally:
            slicer.app.restoreOverrideCursor()
            slicer.util.showStatusMessage("")
        self._refreshPanel()
        return sceneObject

    def _onUndo(self):
        if self.logic.undo():
            self._refreshPanel()

    def _onRedo(self):
        if self.logic.redo():
            self._refreshPanel()

    def _updateHistoryButtons(self):
        self.undoButton.enabled = bool(self.logic.undoSteps)
        self.redoButton.enabled = bool(self.logic.redoSteps)

    def _onBringToCenter(self):
        if self.logic.active is not None:
            self.logic.bringToSliceCenter(self.logic.active)

    def _onDuplicate(self):
        if self.logic.active is not None:
            self.logic.duplicate(self.logic.active)
            self._refreshPanel()

    def _onRemove(self):
        sceneObject = self.logic.active
        if sceneObject is None:
            return
        if not slicer.util.confirmYesNoDisplay(
            _("Remove “{name}” from the scene?\n\nThe original file on the computer is not deleted.").format(
                name=sceneObject.name
            )
        ):
            return
        self.logic.remove(sceneObject)
        self._refreshPanel()

    def _onResetGrid(self):
        if self.logic.active is not None:
            self.logic.resetGrid(self.logic.active)

    def _updateGridButton(self):
        active = self.logic.active
        self.resetGridButton.setVisible(active is not None and active.movable() and active.gridMoved())

    def _onHelp(self):
        """Mostra a ajuda também no clique, para quem não espera a dica aparecer."""
        corner = self.helpButton.mapToGlobal(qt.QPoint(0, self.helpButton.height))
        qt.QToolTip.showText(corner, self.helpButton.toolTip, self.helpButton)

    def _onSlicesMode(self, _index=None):
        self.logic.setSlicesMode(self.slicesModeCombo.currentData)

    def suggestedPlanningPath(self):
        """Subpasta da tomografia, se der para gravar lá; senão, a última pasta usada."""
        name = self.logic.planningFolderName()
        exam = self.logic.examFolder()
        if exam and os.access(exam, os.W_OK):
            return os.path.join(exam, name)
        last = slicer.app.userSettings().value(SETTING_PLAN_FOLDER)
        if last and os.path.isdir(last):
            return os.path.join(last, name)
        return os.path.join(os.path.expanduser("~"), name)

    def _onSavePlanning(self):
        path = qt.QFileDialog.getSaveFileName(
            slicer.util.mainWindow(), _("Save planning"), self.suggestedPlanningPath(), _("Planning folder (*)")
        )
        if not path:
            return
        if os.path.isfile(path):
            slicer.util.errorDisplay(_("A file with this name already exists. Choose another name for the folder."))
            return
        if os.path.isdir(path) and os.listdir(path):
            if not slicer.util.confirmYesNoDisplay(
                _(
                    "This folder already exists and is not empty. "
                    "Save the planning in it, replacing files with the same name?"
                )
            ):
                return
        try:
            planning = self.savePlanning(path)
        except OSError as error:
            slicer.util.errorDisplay(str(error))
            return
        slicer.util.infoDisplay(
            _("Planning saved in:\n{path}\n\nTo resume, open the CT scan and drag {file} into Slicer.").format(
                path=path, file=os.path.basename(planning)
            )
        )

    def savePlanning(self, folder):
        planning = self.logic.savePlanning(folder)
        slicer.app.userSettings().setValue(SETTING_PLAN_FOLDER, os.path.dirname(folder.rstrip(os.sep)))
        return planning

    # ------------------------------------------------------------------ medidas

    def _onMeasure(self):
        self.measurementCounter += 1
        node = slicer.mrmlScene.AddNewNodeByClass(
            "vtkMRMLMarkupsLineNode", _("Measurement {number}").format(number=self.measurementCounter)
        )
        node.CreateDefaultDisplayNodes()
        self.measurements.append(node)
        for event in (slicer.vtkMRMLMarkupsNode.PointModifiedEvent, slicer.vtkMRMLMarkupsNode.PointPositionDefinedEvent):
            self.addObserver(node, event, self._refreshMeasurements)
        selectionNode = slicer.app.applicationLogic().GetSelectionNode()
        selectionNode.SetReferenceActivePlaceNodeClassName("vtkMRMLMarkupsLineNode")
        selectionNode.SetActivePlaceNodeID(node.GetID())
        interactionNode = slicer.app.applicationLogic().GetInteractionNode()
        interactionNode.SetPlaceModePersistence(0)
        interactionNode.SetCurrentInteractionMode(interactionNode.Place)
        self._refreshMeasurements()

    def _refreshMeasurements(self, _caller=None, _event=None):
        self.measurements = [node for node in self.measurements if node.GetScene() is not None]
        self.measureList.clear()
        for node in self.measurements:
            if node.GetNumberOfDefinedControlPoints() == 2:
                value = formatNumber(node.GetLineLengthWorld())
                self.measureList.addItem(f"{node.GetName()}: {value} mm")

    def _onClearMeasurements(self):
        interactionNode = slicer.app.applicationLogic().GetInteractionNode()
        interactionNode.SetCurrentInteractionMode(interactionNode.ViewTransform)
        for node in self.measurements:
            self.removeObserver(node, slicer.vtkMRMLMarkupsNode.PointModifiedEvent, self._refreshMeasurements)
            self.removeObserver(node, slicer.vtkMRMLMarkupsNode.PointPositionDefinedEvent, self._refreshMeasurements)
            if node.GetScene() is not None:
                slicer.mrmlScene.RemoveNode(node)
        self.measurements = []
        self.measurementCounter = 0
        self._refreshMeasurements()

    # ------------------------------------------------------------------ cena

    def _scheduleSync(self, _caller=None, _event=None):
        if not slicer.mrmlScene.IsImporting() and not slicer.mrmlScene.IsClosing():
            self.syncTimer.start()

    def _onSceneChanged(self, _caller=None, _event=None):
        if slicer.mrmlScene.IsClosing() or slicer.mrmlScene.IsImporting():
            return
        self.logic.syncWithScene()
        self._refreshPanel()
        self._refreshVolumeRendering()
        if self.measurements:
            self._refreshMeasurements()

    def _onSceneClose(self, _caller=None, _event=None):
        self.syncTimer.stop()
        self.logic.resetAfterSceneClose()
        self.measurements = []
        self.measurementCounter = 0
        self.measureList.clear()
        self._refreshPanel()
        self.presetWidget.setMRMLVolumePropertyNode(None)


class TADPositionerTest(ScriptedLoadableModuleTest):
    """Testes com tomografia e mini-implante sintéticos, usando eventos de mouse simulados."""

    def setUp(self):
        slicer.mrmlScene.Clear()
        self.setMouseMode("ViewTransform")
        layoutManager = slicer.app.layoutManager()
        layoutManager.setLayout(slicer.vtkMRMLLayoutNode.SlicerLayoutFourUpView)
        slicer.app.processEvents()
        slicer.util.selectModule("TADPositioner")
        slicer.app.processEvents()
        self.widget = slicer.modules.tadpositioner.widgetRepresentation().self()
        self.widget._onSceneClose()
        self.logic = self.widget.logic
        self.logic.setupViews()
        self.widget.adjustButton.checked = True
        self.logic.setShowInSlices(True)
        self.logic.setSlicesMode(SLICES_STILL)

        volume = np.random.default_rng(0).integers(0, 400, (80, 100, 100), dtype=np.int16)
        ijkToRAS = np.diag([0.5, 0.5, 0.5, 1.0])
        ijkToRAS[:3, 3] = [-25.0, -25.0, -20.0]
        self.volume = slicer.util.addVolumeFromArray(volume, ijkToRAS=ijkToRAS)
        slicer.util.setSliceViewerLayers(background=self.volume, fit=True)
        self.stlPath = os.path.join(slicer.app.temporaryPath, "mini_implante_teste.stl")
        self.writeTestStl(self.stlPath)
        slicer.app.processEvents()

    @staticmethod
    def setMouseMode(name):
        node = slicer.app.applicationLogic().GetInteractionNode()
        node.SetCurrentInteractionMode(getattr(node, name))

    @staticmethod
    def writeTestStl(path):
        """Cilindro de 8 mm × 1,6 mm com longo eixo inclinado, como em um STL qualquer."""
        cylinder = vtk.vtkCylinderSource()
        cylinder.SetHeight(8.0)
        cylinder.SetRadius(0.8)
        cylinder.SetResolution(32)
        transform = vtk.vtkTransform()
        transform.Translate(3, -2, 5)
        transform.RotateZ(30)
        transform.RotateX(20)
        transformer = vtk.vtkTransformPolyDataFilter()
        transformer.SetTransform(transform)
        transformer.SetInputConnection(cylinder.GetOutputPort())
        triangles = vtk.vtkTriangleFilter()
        triangles.SetInputConnection(transformer.GetOutputPort())
        writer = vtk.vtkSTLWriter()
        writer.SetFileName(path)
        writer.SetInputConnection(triangles.GetOutputPort())
        writer.Write()

    def add(self):
        """Adiciona pelo botão e leva ao centro do corte axial, como a pessoa faria."""
        added = self.widget.addFiles([self.stlPath])
        self.assertEqual(len(added), 1)
        sceneObject = added[0]
        self.assertTrue(self.logic.bringToSliceCenter(sceneObject))
        self.render()
        return sceneObject

    @staticmethod
    def render():
        slicer.app.processEvents()
        layoutManager = slicer.app.layoutManager()
        for name in layoutManager.sliceViewNames():
            layoutManager.sliceWidget(name).sliceView().forceRender()
        layoutManager.threeDWidget(0).threeDView().forceRender()
        slicer.app.processEvents()

    @staticmethod
    def mouse(interactor, start, end, shift=False, alt=False, steps=10):
        def send(event, x, y):
            interactor.SetEventPosition(int(round(x)), int(round(y)))
            interactor.SetShiftKey(int(shift))
            interactor.SetAltKey(int(alt))
            interactor.InvokeEvent(event)

        send(vtk.vtkCommand.MouseMoveEvent, *start)
        send(vtk.vtkCommand.LeftButtonPressEvent, *start)
        for index in range(1, steps + 1):
            t = index / steps
            send(vtk.vtkCommand.MouseMoveEvent, start[0] + (end[0] - start[0]) * t, start[1] + (end[1] - start[1]) * t)
        send(vtk.vtkCommand.LeftButtonReleaseEvent, *end)
        interactor.SetShiftKey(0)
        interactor.SetAltKey(0)

    def view3D(self):
        view = self.logic.views3D[0]
        # Afasta a câmera das direções dos eixos e enquadra os controles.
        sceneObject = self.logic.active
        camera = view.renderer.GetActiveCamera()
        pivot = sceneObject.pivotWorld()
        camera.SetFocalPoint(*pivot.tolist())
        camera.SetPosition(*(pivot + np.array([70.0, 40.0, 35.0])).tolist())
        camera.SetViewUp(0, 0, 1)
        view.renderer.ResetCameraClippingRange()
        self.render()
        return view

    def runTest(self):
        for test in (
            self.testGeometry,
            self.testAddKeepsFilePosition,
            self.testExistingModelsAreLockedAndListed,
            self.testLockBlocksMovement,
            self.testLockedOtherIsNotClickable,
            self.testParentTransformIsKept,
            self.testColorsUntouched,
            self.testSliceDrag,
            self.testSliceRing,
            self.testSliceFarClickPasses,
            self.testShiftClickMovesObject,
            self.testControlSizes,
            self.test3DMoveArrow,
            self.test3DPivotArrow,
            self.test3DRing,
            self.test3DFarDragMovesCamera,
            self.testAxisFacingCameraIsIgnored,
            self.testMeasureModeHasPriority,
            self.testSlowMode,
            self.testAdjustOff,
            self.testHideInSlices,
            self.testSliceModes,
            self.testDuplicateAndRemove,
            self.testLastAddFolder,
            self.testSuggestedPlanningFolder,
            self.testPlanningRoundTrip,
            self.testTranslation,
            self.testEyes,
            self.testMargin,
            self.testBodyDrag2D,
            self.testBodyDrag3D,
            self.testCreateMiniImplant,
            self.testResizeMiniImplant,
            self.testVolumeRendering,
            self.testNewMiniImplantEntersAtSlices,
            self.testStlKeepsFilePositionAndLocks,
            self.test3DShiftRing,
            self.testSizeDrawing,
            self.testDataProbe,
            self.testUndoMovements,
            self.testUndoResize,
            self.testUndoRemoveAndCreate,
            self.testUndoKeepsOutsideChanges,
            self.testUndoShortcut,
            self.testMiniImplantColors,
            self.testMeasureIcon,
        ):
            self.setUp()
            self.delayDisplay(test.__name__, 1)
            test()
        self.delayDisplay("Todos os testes passaram", 1)

    def assertClose(self, first, second, tolerance=1e-3, message=None):
        self.assertLessEqual(float(np.linalg.norm(np.asarray(first) - np.asarray(second))), tolerance, message)

    def treeItem(self, sceneObject):
        return self.widget.tree.topLevelItem(self.logic.objects.index(sceneObject))

    def testGeometry(self):
        sceneObject = self.widget.addFiles([self.stlPath])[0]
        self.assertAlmostEqual(sceneObject.length, 8.0, delta=0.01)
        self.assertAlmostEqual(sceneObject.diameter, 1.6, delta=0.02)
        transform = vtk.vtkTransform()
        transform.RotateZ(30)
        transform.RotateX(20)
        # O Slicer lê STL em LPS: X e Y do arquivo chegam invertidos em relação ao exame.
        expected = np.array(transform.TransformVector(0, 1, 0)) * [-1, -1, 1]
        self.assertGreater(abs(float(sceneObject.axes[:, 2] @ expected)), 0.9999)
        self.assertClose(sceneObject.center, [-3, 2, 5], 0.01)
        self.assertAlmostEqual(np.linalg.det(sceneObject.axes), 1.0, delta=1e-6)

    def testAddKeepsFilePosition(self):
        first, second = self.widget.addFiles([self.stlPath, self.stlPath])
        self.assertEqual(first.name, "mini_implante_teste")
        self.assertEqual(second.name, "mini_implante_teste (2)")
        self.assertClose(first.matrix(), np.eye(4), 1e-12, "deve entrar na posição gravada no arquivo")
        self.assertIsNone(first.ownTransform(), "sem mover, o módulo não cria transformação")
        self.assertFalse(first.locked)
        self.assertIs(self.logic.active, second)
        self.assertEqual(self.widget.tree.topLevelItemCount, 2)
        self.assertEqual(self.treeItem(first).text(0), "mini_implante_teste")
        self.assertEqual(self.treeItem(first).checkState(COLUMN_LOCKED), qt.Qt.Unchecked)
        self.assertEqual(self.treeItem(first).toolTip(0), self.stlPath)

        self.assertTrue(self.logic.bringToSliceCenter(first))
        self.assertClose(first.pivotWorld(), self.logic.sliceCenter(), 1e-6)

    def testExistingModelsAreLockedAndListed(self):
        modelNode = slicer.util.loadModel(self.stlPath)
        modelNode.SetName("maxila")
        self.render()
        sceneObject = self.logic.objectFor(modelNode)
        self.assertIsNotNone(sceneObject, "modelo carregado do jeito tradicional deve aparecer na lista")
        self.assertTrue(sceneObject.locked)
        self.assertEqual(self.treeItem(sceneObject).text(0), "maxila")
        self.assertEqual(self.treeItem(sceneObject).checkState(COLUMN_LOCKED), qt.Qt.Checked)
        handles = [node for node in slicer.util.getNodesByClass("vtkMRMLModelNode") if node.GetHideFromEditors()]
        for node in handles:
            self.assertIsNone(self.logic.objectFor(node), "controles internos não entram na lista")

        # Modelos abertos pelo Add Data chegam sem contorno nos cortes; destravar deve ligá-lo.
        modelNode.GetDisplayNode().SetVisibility2D(False)
        self.widget.setLocked(sceneObject, False)
        self.assertTrue(modelNode.GetDisplayNode().GetVisibility2D(), "destravar liga o contorno nos cortes")

        # Com "Mostrar objetos nos cortes" desligado, o contorno só aparece ao religar.
        self.widget.setLocked(sceneObject, True)
        modelNode.GetDisplayNode().SetVisibility2D(False)
        self.logic.setShowInSlices(False)
        self.widget.setLocked(sceneObject, False)
        self.assertFalse(modelNode.GetDisplayNode().GetVisibility2D())
        self.logic.setShowInSlices(True)
        self.assertTrue(modelNode.GetDisplayNode().GetVisibility2D())

    def testLockBlocksMovement(self):
        sceneObject = self.add()
        self.widget.setLocked(sceneObject, True)
        self.assertTrue(sceneObject.locked)
        self.assertFalse(self.widget.centerButton.enabled)
        red = self.logic.views2D["Red"]
        before = sceneObject.matrix()
        start = self.logic._xyFromWorld(red, sceneObject.pivotWorld())
        self.mouse(red.interactor, start, start + np.array([30.0, 0.0]))
        self.mouse(red.interactor, start + np.array([20.0, 5.0]), start + np.array([20.0, 5.0]), shift=True, steps=1)
        self.assertClose(sceneObject.matrix(), before, 1e-12, "travado não pode se mover")
        self.assertFalse(red.point.GetVisibility())
        self.assertFalse(next(iter(self.logic.handleNodes.values())).GetDisplayNode().GetVisibility())
        self.assertFalse(self.logic.bringToSliceCenter(sceneObject))

        self.widget.setLocked(sceneObject, False)
        self.assertTrue(red.point.GetVisibility())
        self.mouse(red.interactor, start, start + np.array([30.0, 0.0]))
        self.assertGreater(np.abs(sceneObject.matrix() - before).max(), 0.5)

    def testLockedOtherIsNotClickable(self):
        locked = self.add()
        active = self.logic.duplicate(locked)
        self.widget.setLocked(locked, True)
        self.logic.setActive(active)
        red = self.logic.views2D["Red"]
        point = self.logic._xyFromWorld(red, locked.pivotWorld())
        self.mouse(red.interactor, point, point, steps=1)
        self.assertIs(self.logic.active, active, "clicar em objeto travado não o seleciona")

        self.widget.setLocked(locked, False)
        self.mouse(red.interactor, point, point, steps=1)
        self.assertIs(self.logic.active, locked)

    def testParentTransformIsKept(self):
        modelNode = slicer.util.loadModel(self.stlPath)
        outer = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLLinearTransformNode", "transformação da pessoa")
        outer.SetMatrixTransformToParent(slicer.util.vtkMatrixFromArray(translationMatrix([5.0, 0.0, 0.0])))
        modelNode.SetAndObserveTransformNodeID(outer.GetID())
        self.render()
        sceneObject = self.logic.objectFor(modelNode)
        self.widget.setLocked(sceneObject, False)
        before = sceneObject.centerWorld()
        self.logic.setActive(sceneObject)
        sceneObject.translate([1.0, 2.0, 3.0])
        self.assertClose(sceneObject.centerWorld(), before + [1.0, 2.0, 3.0], 1e-9)
        self.assertClose(matrixToWorld(outer), translationMatrix([5.0, 0.0, 0.0]), 1e-12)
        self.assertIs(sceneObject.ownTransform().GetParentTransformNode(), outer)

    def testColorsUntouched(self):
        first = self.add()
        firstDisplay = first.modelNode.GetDisplayNode()
        firstDisplay.SetColor(0.1, 0.7, 0.3)
        firstDisplay.SetSliceIntersectionThickness(1)
        second = self.logic.duplicate(first)
        self.assertIs(self.logic.active, second)
        self.assertEqual(firstDisplay.GetColor(), (0.1, 0.7, 0.3))
        self.assertEqual(firstDisplay.GetSliceIntersectionThickness(), 1)
        self.logic.setActive(first)
        self.assertEqual(firstDisplay.GetColor(), (0.1, 0.7, 0.3), "a cor do objeto não muda ao selecionar")
        self.assertEqual(firstDisplay.GetSliceIntersectionThickness(), 1 + ACTIVE_CONTOUR_EXTRA)
        self.logic.setActive(second)
        self.assertEqual(firstDisplay.GetSliceIntersectionThickness(), 1, "o contorno volta ao normal")

    def testSliceDrag(self):
        sceneObject = self.add()
        self.setMouseMode("AdjustWindowLevel")
        red = self.logic.views2D["Red"]
        before = sceneObject.pivotWorld()
        offset = red.sliceNode.GetSliceOffset()
        displayNode = self.volume.GetDisplayNode()
        window = displayNode.GetWindow()
        start = self.logic._xyFromWorld(red, before)
        end = (start[0] + 40, start[1] + 25)
        self.mouse(red.interactor, start, end)
        expected = self.logic._worldFromXY(red, *end) - self.logic._worldFromXY(red, *np.round(start))
        self.assertClose(sceneObject.pivotWorld() - before, expected, 0.05)
        self.assertAlmostEqual(red.sliceNode.GetSliceOffset(), offset, delta=1e-6)
        self.assertEqual(displayNode.GetWindow(), window, "o arraste não pode mudar o brilho da imagem")

    def testSliceRing(self):
        sceneObject = self.add()
        self.setMouseMode("AdjustWindowLevel")
        red = self.logic.views2D["Red"]
        pivot = sceneObject.pivotWorld()
        longAxis = sceneObject.frameMatrix()[:3, 2]
        center = self.logic._xyFromWorld(red, pivot)
        radius = self.logic._ringRadiusPixels(red, sceneObject)
        window = self.volume.GetDisplayNode().GetWindow()
        self.mouse(red.interactor, (center[0] + radius, center[1]), (center[0], center[1] + radius))
        normal = slicer.util.arrayFromVTKMatrix(red.sliceNode.GetSliceToRAS())[:3, 2]
        rotated = sceneObject.frameMatrix()[:3, 2]
        self.assertClose(sceneObject.pivotWorld(), pivot, 1e-6, "o centro do giro não pode sair do lugar")
        self.assertAlmostEqual(float(longAxis @ normal), float(rotated @ normal), delta=1e-6)
        inPlaneBefore = longAxis - normal * (longAxis @ normal)
        inPlaneAfter = rotated - normal * (rotated @ normal)
        cosine = inPlaneBefore @ inPlaneAfter / (np.linalg.norm(inPlaneBefore) * np.linalg.norm(inPlaneAfter))
        self.assertAlmostEqual(math.degrees(math.acos(min(1.0, abs(cosine)))), 90.0, delta=3.0)
        self.assertEqual(self.volume.GetDisplayNode().GetWindow(), window)

    def testSliceFarClickPasses(self):
        sceneObject = self.add()
        self.setMouseMode("AdjustWindowLevel")
        red = self.logic.views2D["Red"]
        before = sceneObject.matrix()
        displayNode = self.volume.GetDisplayNode()
        window = displayNode.GetWindow()
        size = red.sliceNode.GetDimensions()
        self.mouse(red.interactor, (15, 15), (15 + size[0] // 4, 15 + size[1] // 4))
        self.assertClose(sceneObject.matrix(), before)
        self.assertNotEqual(displayNode.GetWindow(), window, "fora dos controles o Slicer deve agir normalmente")

    def testShiftClickMovesObject(self):
        sceneObject = self.add()
        red = self.logic.views2D["Red"]
        # Centro do giro fora do meio: é ele que deve cair no ponto clicado.
        sceneObject.setPivotWorld(sceneObject.pivotWorld() + sceneObject.frameMatrix()[:3, 2] * 1.5)
        pivotInModel = sceneObject.pivot.copy()
        rotation = sceneObject.matrix()[:3, :3]
        center = self.logic._xyFromWorld(red, sceneObject.pivotWorld())
        target = (center[0] + 30, center[1] - 20)
        self.mouse(red.interactor, target, target, shift=True, steps=1)
        self.assertClose(sceneObject.matrix()[:3, :3], rotation, 1e-12, "a angulação não pode mudar")
        self.assertClose(sceneObject.pivot, pivotInModel, 1e-12, "o centro do giro vai junto")
        self.assertClose(sceneObject.pivotWorld(), self.logic._worldFromXY(red, *np.round(target)), 0.01)
        self.widget._onResetGrid()
        self.assertClose(sceneObject.pivotWorld(), sceneObject.centerWorld())

    def testControlSizes(self):
        sceneObject = self.add()
        length = sceneObject.length
        red = self.logic.views2D["Red"]
        self.assertAlmostEqual(MOVE_ARROW_POSITION, 1.08)
        self.assertAlmostEqual(RING_RADIUS, 0.675)
        node = self.logic.handleNodes[("rotate", 2)]
        bounds = [0.0] * 6
        node.GetPolyData().GetBounds(bounds)
        self.assertAlmostEqual((bounds[1] - bounds[0]) / 2.0, (0.675 + 0.0162) * length, delta=0.01)
        millimetersPerPixel = np.linalg.norm(slicer.util.arrayFromVTKMatrix(red.sliceNode.GetXYToRAS())[:3, 0])
        expected = max(24.0 * devicePixelRatio(red.view), 0.75 * length / millimetersPerPixel)
        self.assertAlmostEqual(self.logic._ringRadiusPixels(red, sceneObject), expected)

    def arrowDrag(self, view, sceneObject, kind, position, pixels=40, alt=False, shift=False):
        frame = sceneObject.frameMatrix()
        axis, pivot = frame[:3, 2], frame[:3, 3]
        point = pivot + axis * position * sceneObject.length
        start = self.logic._project(view, point)
        direction = self.logic._project(view, point + axis) - start
        unit = direction / np.linalg.norm(direction)
        hit = self.logic._hit3D(view, *np.round(start))
        self.assertIsNotNone(hit)
        self.assertEqual(hit[0], (kind, 2, 1))
        self.mouse(view.interactor, start, start + unit * pixels, alt=alt, shift=shift)
        return axis, np.linalg.norm(direction)

    def test3DMoveArrow(self):
        sceneObject = self.add()
        view = self.view3D()
        camera = np.array(view.renderer.GetActiveCamera().GetPosition())
        before = sceneObject.pivotWorld()
        axis, rate = self.arrowDrag(view, sceneObject, "move", MOVE_ARROW_POSITION)
        moved = sceneObject.pivotWorld() - before
        self.assertAlmostEqual(float(moved @ axis), 40.0 / rate, delta=0.25 * 40.0 / rate)
        self.assertClose(moved, axis * float(moved @ axis), 1e-6, "deve andar só ao longo do eixo")
        self.assertClose(view.renderer.GetActiveCamera().GetPosition(), camera, 1e-9, "a câmera não pode girar")

    def test3DPivotArrow(self):
        sceneObject = self.add()
        view = self.view3D()
        matrix = sceneObject.matrix()
        before = sceneObject.pivotWorld()
        self.assertFalse(any(key[0] == "pivot" for key in self.logic.handleNodes), "sem setas menores")
        axis, _ = self.arrowDrag(view, sceneObject, "move", MOVE_ARROW_POSITION, shift=True)
        self.assertClose(sceneObject.matrix(), matrix, 1e-12, "Shift + seta não pode mover o objeto")
        moved = sceneObject.pivotWorld() - before
        self.assertGreater(float(moved @ axis), 0.1)
        self.assertClose(moved, axis * float(moved @ axis), 1e-6)

    def test3DRing(self):
        sceneObject = self.add()
        view = self.view3D()
        camera = np.array(view.renderer.GetActiveCamera().GetPosition())
        frame = sceneObject.frameMatrix()
        pivot = frame[:3, 3]
        axis, side, longAxis = frame[:3, 0], frame[:3, 1], frame[:3, 2]
        grab = pivot + RING_RADIUS * sceneObject.length * longAxis  # círculo em torno do eixo X
        tangent = np.cross(axis, grab - pivot)
        start = self.logic._project(view, grab)
        direction = self.logic._project(view, grab + tangent * 0.01) - start
        hit = self.logic._hit3D(view, *np.round(start))
        self.assertEqual(hit[0], ("rotate", 0))
        self.mouse(view.interactor, start, start + direction / np.linalg.norm(direction) * 30)
        after = sceneObject.frameMatrix()
        self.assertClose(after[:3, 3], pivot, 1e-6, "o centro do giro não pode sair do lugar")
        self.assertClose(after[:3, 0], axis, 1e-6, "o eixo do círculo não pode mudar")
        self.assertGreater(float(np.degrees(np.arccos(np.clip(after[:3, 2] @ longAxis, -1, 1)))), 1.0)
        self.assertClose(view.renderer.GetActiveCamera().GetPosition(), camera, 1e-9)
        # X × Z = -Y: arrastar no sentido da tangente leva o longo eixo para o lado -Y.
        self.assertLess(float(after[:3, 2] @ side), 0.0, "deve girar para o lado arrastado")

    def test3DFarDragMovesCamera(self):
        sceneObject = self.add()
        view = self.view3D()
        matrix = sceneObject.matrix()
        camera = np.array(view.renderer.GetActiveCamera().GetPosition())
        self.mouse(view.interactor, (12, 12), (80, 60))
        self.assertClose(sceneObject.matrix(), matrix, 1e-12)
        moved = np.linalg.norm(np.array(view.renderer.GetActiveCamera().GetPosition()) - camera)
        self.assertGreater(moved, 1.0, "fora dos controles a câmera deve girar normalmente")

    def testAxisFacingCameraIsIgnored(self):
        sceneObject = self.add()
        view = self.view3D()
        camera = view.renderer.GetActiveCamera()
        frame = sceneObject.frameMatrix()
        camera.SetPosition(*(frame[:3, 3] + frame[:3, 2] * 90.0).tolist())
        camera.SetViewUp(*frame[:3, 0].tolist())
        view.renderer.ResetCameraClippingRange()
        self.render()
        matrix = sceneObject.matrix()
        start = self.logic._project(view, frame[:3, 3] + frame[:3, 2] * MOVE_ARROW_POSITION * sceneObject.length)
        self.mouse(view.interactor, start, start + np.array([30.0, 0.0]))
        self.assertClose(sceneObject.matrix(), matrix, 1e-9, "um eixo de frente para a tela não pode dar saltos")

    def testMeasureModeHasPriority(self):
        sceneObject = self.add()
        self.widget._onMeasure()
        red = self.logic.views2D["Red"]
        before = sceneObject.matrix()
        start = np.round(self.logic._xyFromWorld(red, sceneObject.pivotWorld()))
        end = start + np.array([30.0, 0.0])
        self.mouse(red.interactor, start, start, steps=1)
        self.render()
        self.mouse(red.interactor, end, end, steps=1)
        self.render()
        self.assertClose(sceneObject.matrix(), before, 1e-12, "medindo, o clique é da medida")
        line = self.widget.measurements[0]
        self.assertEqual(line.GetNumberOfDefinedControlPoints(), 2)
        expected = np.linalg.norm(self.logic._worldFromXY(red, *end) - self.logic._worldFromXY(red, *start))
        self.assertAlmostEqual(line.GetLineLengthWorld(), expected, delta=0.05)
        self.assertEqual(self.widget.measureList.count, 1)
        self.assertTrue(self.widget.measureList.item(0).text().startswith(_("Measurement {number}").format(number=1) + ": "))
        self.widget._onClearMeasurements()
        self.assertEqual(len(self.widget.measurements), 0)

    def testSlowMode(self):
        sceneObject = self.add()
        red = self.logic.views2D["Red"]
        before = sceneObject.pivotWorld()
        start = self.logic._xyFromWorld(red, before)
        self.mouse(red.interactor, start, (start[0] + 50, start[1]), alt=True)
        slow = np.linalg.norm(sceneObject.pivotWorld() - before)
        normal = np.linalg.norm(self.logic._worldFromXY(red, 50, 0) - self.logic._worldFromXY(red, 0, 0))
        self.assertAlmostEqual(slow, normal * SLOW_FACTOR, delta=normal * 0.03)

    def testAdjustOff(self):
        sceneObject = self.add()
        self.widget.adjustButton.checked = False
        slicer.app.processEvents()
        red = self.logic.views2D["Red"]
        before = sceneObject.matrix()
        start = self.logic._xyFromWorld(red, sceneObject.pivotWorld())
        self.mouse(red.interactor, start, (start[0] + 30, start[1]))
        self.assertClose(sceneObject.matrix(), before)
        self.assertFalse(red.point.GetVisibility())
        self.assertFalse(next(iter(self.logic.handleNodes.values())).GetDisplayNode().GetVisibility())
        self.widget.adjustButton.checked = True

    def testHideInSlices(self):
        sceneObject = self.add()
        other = slicer.util.loadModel(self.stlPath)
        other.GetDisplayNode().SetVisibility2D(False)
        self.render()
        red = self.logic.views2D["Red"]
        self.assertTrue(red.point.GetVisibility())
        self.assertTrue(sceneObject.modelNode.GetDisplayNode().GetVisibility2D(), "contorno ligado ao adicionar")
        self.logic.setShowInSlices(False)
        slicer.app.processEvents()
        self.assertFalse(red.point.GetVisibility())
        self.assertFalse(red.circle.GetVisibility())
        self.assertFalse(sceneObject.modelNode.GetDisplayNode().GetVisibility2D())
        before = sceneObject.matrix()
        start = self.logic._xyFromWorld(red, sceneObject.pivotWorld())
        self.mouse(red.interactor, start, (start[0] + 30, start[1]))
        self.assertClose(sceneObject.matrix(), before)
        self.logic.setShowInSlices(True)
        self.assertTrue(sceneObject.modelNode.GetDisplayNode().GetVisibility2D())
        self.assertFalse(other.GetDisplayNode().GetVisibility2D(), "volta ao estado que cada objeto tinha")

    def testSliceModes(self):
        logic = TADPositionerLogic()
        self.assertEqual(logic.slicesMode, SLICES_STILL, "padrão: cortes parados")
        logic.cleanup()
        self.assertEqual(self.widget.slicesModeCombo.itemData(0), SLICES_STILL)
        sceneObject = self.add()
        view = self.view3D()
        yellow = self.logic.views2D["Yellow"]
        original = slicer.util.arrayFromVTKMatrix(yellow.sliceNode.GetSliceToRAS())

        self.logic.setSlicesMode(SLICES_STILL)
        offset = yellow.sliceNode.GetSliceOffset()
        self.arrowDrag(view, sceneObject, "move", MOVE_ARROW_POSITION)
        self.assertEqual(yellow.sliceNode.GetSliceOffset(), offset)

        self.logic.setSlicesMode(SLICES_FOLLOW)
        for sliceView in self.logic.views2D.values():
            self.assertLess(self.logic._sliceDistance(sliceView, sceneObject.pivotWorld()), 1e-3)

        self.logic.setSlicesMode(SLICES_ALIGN)
        longAxis = sceneObject.frameMatrix()[:3, 2]
        for name, contains in (("Yellow", True), ("Green", True), ("Red", False)):
            normal = slicer.util.arrayFromVTKMatrix(self.logic.views2D[name].sliceNode.GetSliceToRAS())[:3, 2]
            self.assertAlmostEqual(abs(float(normal @ longAxis)), 0.0 if contains else 1.0, delta=1e-6)

        self.logic.setSlicesMode(SLICES_STILL)
        self.assertClose(
            slicer.util.arrayFromVTKMatrix(yellow.sliceNode.GetSliceToRAS())[:3, :3], original[:3, :3], 1e-9
        )

    def testDuplicateAndRemove(self):
        first = self.add()
        second = self.logic.duplicate(first)
        self.assertIs(self.logic.active, second)
        self.assertEqual(second.name, "mini_implante_teste (2)")
        self.assertFalse(second.locked)
        self.assertGreater(np.linalg.norm(second.pivotWorld() - first.pivotWorld()), 3.0 - 1e-6)

        answers = []
        original = slicer.util.confirmYesNoDisplay
        try:
            slicer.util.confirmYesNoDisplay = lambda *args, **kwargs: answers.pop(0)
            answers.append(False)
            self.widget._onRemove()
            self.assertEqual(len(self.logic.objects), 2, "sem confirmar, nada é apagado")
            answers.append(True)
            own = second.ownTransform()
            self.widget._onRemove()
        finally:
            slicer.util.confirmYesNoDisplay = original
        self.assertEqual(len(self.logic.objects), 1)
        self.assertIsNone(second.modelNode.GetScene())
        self.assertIsNone(own.GetScene(), "a transformação do módulo sai junto")
        self.assertEqual(self.widget.tree.topLevelItemCount, 1)

        slicer.mrmlScene.RemoveNode(first.modelNode)
        self.render()
        self.assertEqual(len(self.logic.objects), 0)
        self.assertEqual(self.widget.tree.topLevelItemCount, 0)

    def testLastAddFolder(self):
        self.widget.addFiles([self.stlPath])
        self.assertEqual(slicer.app.userSettings().value(SETTING_ADD_FOLDER), os.path.dirname(self.stlPath))

    def testSuggestedPlanningFolder(self):
        examFolder = os.path.join(slicer.app.temporaryPath, "exame_teste")
        shutil.rmtree(examFolder, ignore_errors=True)
        os.makedirs(examFolder)
        self.assertTrue(slicer.util.saveNode(self.volume, os.path.join(examFolder, "tomografia.nrrd")))
        self.assertEqual(self.logic.examFolder(), examFolder)
        suggested = self.widget.suggestedPlanningPath()
        self.assertEqual(os.path.dirname(suggested), examFolder)
        self.assertTrue(os.path.basename(suggested).startswith(_("Planning {date}").format(date="")))
        self.assertEqual(
            self.logic.planningFolderName(datetime.datetime(2026, 11, 21, 14, 30)),
            _("Planning {date}").format(date="2026-11-21 14h30"),
        )

    def testTranslation(self):
        try:
            self.assertEqual(installTranslation("pt_BR"), "pt_BR")
            self.assertEqual(_("Remove"), "Remover")
            self.assertEqual(planningFileName(), "planejamento.mrml")
            self.assertEqual(formatNumber(1.5), "1,50")
            self.assertEqual(miniImplantName(10, 2, 1.5), "Ø1,5 × C10 × T2")
            self.assertIsNone(installTranslation("en_US"))
            self.assertEqual(_("Remove"), "Remove")
            self.assertEqual(planningFileName(), "planning.mrml")
            self.assertEqual(formatNumber(1.5), "1.50")
        finally:
            installTranslation()

    def testPlanningRoundTrip(self):
        moved = self.add()
        moved.translate([4.0, -3.0, 2.0])
        moved.rotate([0.3, 0.5, 0.8], 0.7)
        moved.setPivotWorld(moved.pivotWorld() + moved.frameMatrix()[:3, 2])
        moved.rotateGrid([0.0, 1.0, 0.2], 0.5)
        grid = moved.frameMatrix(grid=True)
        moved.setShowMargin(True)
        locked = self.logic.duplicate(moved)
        locked.setShowMargin(False)
        self.widget.setLocked(locked, True)
        expected = {item.name: (item.matrix(), item.locked, item.pivot.copy(), item.showMargin) for item in self.logic.objects}

        folder = os.path.join(slicer.app.temporaryPath, "Planejamento teste")
        shutil.rmtree(folder, ignore_errors=True)
        planning = self.widget.savePlanning(folder)
        self.assertTrue(os.path.isfile(planning))
        self.assertEqual(
            sorted(name for name in os.listdir(folder) if name.endswith(".stl")),
            ["mini_implante_teste (2).stl", "mini_implante_teste.stl"],
        )
        # A pasta pode mudar de lugar: as referências do planejamento são relativas.
        movedFolder = folder + " movida"
        shutil.rmtree(movedFolder, ignore_errors=True)
        shutil.move(folder, movedFolder)

        for item in list(self.logic.objects):
            self.logic.remove(item)
        self.render()
        self.assertEqual(len(self.logic.objects), 0)

        slicer.util.loadScene(os.path.join(movedFolder, planningFileName()))
        self.render()
        self.assertIsNotNone(self.volume.GetScene(), "abrir o planejamento não pode fechar a tomografia")
        self.assertEqual(sorted(item.name for item in self.logic.objects), sorted(expected))
        for item in self.logic.objects:
            matrix, wasLocked, pivot, margin = expected[item.name]
            self.assertEqual(item.showMargin, margin, "a margem volta como estava")
            self.assertClose(item.matrix(), matrix, 1e-4, f"{item.name} deve voltar na mesma posição")
            self.assertEqual(item.locked, wasLocked)
            self.assertClose(item.pivot, pivot, 1e-4)
            self.assertClose(item.frameMatrix(grid=True)[:3, :3], grid[:3, :3], 1e-4, "a grade volta como estava")
            self.assertIsNotNone(item.ownTransform())

    def testEyes(self):
        sceneObject = self.add()
        red = self.logic.views2D["Red"]
        view = self.view3D()
        display = sceneObject.modelNode.GetDisplayNode()
        handle = next(iter(self.logic.handleNodes.values())).GetDisplayNode()
        self.assertTrue(handle.GetVisibility())
        self.assertFalse(eyeIcon(True).isNull())

        self.widget.clickColumn(sceneObject, COLUMN_3D)
        self.assertFalse(display.GetVisibility3D(), "olho 3D fechado esconde o objeto no 3D")
        self.assertTrue(display.GetVisibility2D(), "e não mexe nos cortes")
        self.assertFalse(handle.GetVisibility(), "sem setas e círculos no 3D")
        self.assertTrue(red.point.GetVisibility())
        pivot = self.logic._project(view, sceneObject.pivotWorld())
        self.assertIsNone(self.logic._bodyAt3D(view, *pivot), "escondido no 3D não é clicável no 3D")
        self.widget.clickColumn(sceneObject, COLUMN_3D)
        self.assertTrue(display.GetVisibility3D())
        self.assertTrue(handle.GetVisibility())

        self.widget.clickColumn(sceneObject, COLUMN_SLICES)
        self.assertFalse(display.GetVisibility2D())
        self.assertTrue(display.GetVisibility3D())
        self.assertFalse(red.point.GetVisibility(), "sem ponto e círculo nos cortes")
        before = sceneObject.matrix()
        start = self.logic._xyFromWorld(red, sceneObject.pivotWorld())
        self.mouse(red.interactor, start, (start[0] + 30, start[1]))
        self.assertClose(sceneObject.matrix(), before, 1e-12, "escondido nos cortes não se move pelos cortes")
        # Com "Mostrar objetos nos cortes" desligado, o olho guarda a escolha para quando religar.
        self.logic.setShowInSlices(False)
        self.widget.clickColumn(sceneObject, COLUMN_SLICES)
        self.assertFalse(display.GetVisibility2D())
        self.assertTrue(self.logic.wantsInSlices(sceneObject))
        self.logic.setShowInSlices(True)
        self.assertTrue(display.GetVisibility2D())
        self.assertTrue(red.point.GetVisibility())

    def marginTriangles(self, view):
        polyData = view.margin.GetMapper().GetInput()
        points = vtk_np.vtk_to_numpy(polyData.GetPoints().GetData())
        cells = vtk_np.vtk_to_numpy(polyData.GetPolys().GetConnectivityArray()).reshape(-1, 3)
        return points, cells

    def testMargin(self):
        sceneObject = self.add()
        red = self.logic.views2D["Red"]
        self.assertFalse(red.margin.GetVisibility())
        self.widget.clickColumn(sceneObject, COLUMN_MARGIN)
        self.assertTrue(sceneObject.showMargin)
        self.assertTrue(red.margin.GetVisibility())
        points, cells = self.marginTriangles(red)
        self.assertGreater(len(cells), 10)
        # Cada triângulo da faixa fica entre a superfície do objeto e 0,75 mm dela.
        distances = []
        for triangle in cells[:: max(1, len(cells) // 300)]:
            centroid = points[triangle].mean(axis=0)
            distances.append(sceneObject.distanceToSurface(self.logic._worldFromXY(red, centroid[0], centroid[1])))
        self.assertGreater(min(distances), -0.05, "o próprio objeto fica vazado")
        self.assertLess(max(distances), SAFETY_MARGIN + 0.1)
        self.assertGreater(max(distances), SAFETY_MARGIN - 0.25)
        # Acompanha o objeto ao mover.
        firstPoint = points.mean(axis=0).copy()
        sceneObject.translate(self.logic._worldFromXY(red, 20, 0) - self.logic._worldFromXY(red, 0, 0))
        self.logic._afterMove()
        points, _cells = self.marginTriangles(red)
        self.assertAlmostEqual(float(points.mean(axis=0)[0] - firstPoint[0]), 20.0, delta=1.0)
        self.widget.clickColumn(sceneObject, COLUMN_MARGIN)
        self.assertFalse(red.margin.GetVisibility())

    def bodyPoint2D(self, view, sceneObject):
        """Ponto do corpo no corte, longe do ponto central e do círculo azul."""
        normal = slicer.util.arrayFromVTKMatrix(view.sliceNode.GetSliceToRAS())[:3, 2]
        axis = sceneObject.frameMatrix()[:3, 2]
        inPlane = axis - normal * (axis @ normal)
        inPlane /= np.linalg.norm(inPlane)
        pivot = sceneObject.pivotWorld()
        for millimeters in np.arange(4.0, 0.5, -0.25):
            xy = np.round(self.logic._xyFromWorld(view, pivot + inPlane * millimeters))
            if self.logic._hit2D(view, *xy) == "body" and np.linalg.norm(xy - self.logic._xyFromWorld(view, pivot)) > 15:
                return xy
        self.fail("nenhum ponto do corpo encontrado no corte")

    def testBodyDrag2D(self):
        sceneObject = self.add()
        self.setMouseMode("AdjustWindowLevel")
        red = self.logic.views2D["Red"]
        window = self.volume.GetDisplayNode().GetWindow()
        start = self.bodyPoint2D(red, sceneObject)
        rotation = sceneObject.matrix()[:3, :3].copy()
        before = sceneObject.pivotWorld()
        end = start + np.array([30.0, -20.0])
        self.mouse(red.interactor, start, end)
        expected = self.logic._worldFromXY(red, *end) - self.logic._worldFromXY(red, *start)
        self.assertClose(sceneObject.pivotWorld() - before, expected, 0.05)
        self.assertClose(sceneObject.matrix()[:3, :3], rotation, 1e-12, "arrastar o corpo não gira")
        self.assertEqual(self.volume.GetDisplayNode().GetWindow(), window)

        # Clicar e arrastar outro objeto destravado: seleciona e move de uma vez.
        other = self.logic.duplicate(sceneObject)
        self.logic.setActive(sceneObject)
        self.render()
        otherBefore = other.pivotWorld()
        point = np.round(self.logic._xyFromWorld(red, other.pivotWorld()))
        self.mouse(red.interactor, point, point + np.array([0.0, 25.0]))
        self.assertIs(self.logic.active, other)
        self.assertGreater(np.linalg.norm(other.pivotWorld() - otherBefore), 0.5)

    def testBodyDrag3D(self):
        sceneObject = self.add()
        view = self.view3D()
        camera = view.renderer.GetActiveCamera()
        cameraPosition = np.array(camera.GetPosition())
        frame = sceneObject.frameMatrix()
        start = None
        for millimeters in (2.5, 2.0, 3.0, 1.5, -2.5):
            candidate = np.round(self.logic._project(view, frame[:3, 3] + frame[:3, 2] * millimeters))
            if self.logic._hit3D(view, *candidate) is None and self.logic._bodyAt3D(view, *candidate) is not None:
                start = candidate
                break
        self.assertIsNotNone(start, "nenhum ponto do corpo livre dos controles")
        rotation = sceneObject.matrix()[:3, :3].copy()
        before = sceneObject.pivotWorld()
        self.mouse(view.interactor, start, start + np.array([40.0, 0.0]))
        moved = sceneObject.pivotWorld() - before
        self.assertGreater(np.linalg.norm(moved), 0.5)
        self.assertAlmostEqual(float(moved @ np.array(camera.GetDirectionOfProjection())), 0.0, delta=1e-6,
                               msg="move no plano da tela")
        self.assertClose(sceneObject.matrix()[:3, :3], rotation, 1e-12)
        self.assertClose(camera.GetPosition(), cameraPosition, 1e-9, "a câmera não pode girar")

        # Outro objeto destravado: clicar no corpo dele seleciona e já arrasta.
        other = self.logic.duplicate(sceneObject)
        self.logic.setActive(sceneObject)
        self.render()
        point = np.round(self.logic._project(view, other.centerWorld()))
        if self.logic._hit3D(view, *point) is None:
            otherBefore = other.pivotWorld()
            self.mouse(view.interactor, point, point + np.array([0.0, 30.0]))
            self.assertIs(self.logic.active, other)
            self.assertGreater(np.linalg.norm(other.pivotWorld() - otherBefore), 0.5)

        # Objeto travado não é arrastado: a câmera gira normalmente.
        self.widget.setLocked(self.logic.active, True)
        locked = self.logic.active
        lockedMatrix = locked.matrix()
        point = np.round(self.logic._project(view, locked.centerWorld()))
        self.mouse(view.interactor, point, point + np.array([40.0, 0.0]))
        self.assertClose(locked.matrix(), lockedMatrix, 1e-12)

    def testCreateMiniImplant(self):
        dialog, boxes, buttons = self.widget.makeCreateDialog()
        self.assertEqual(len(boxes), 3)
        self.assertIsNotNone(buttons.button(qt.QDialogButtonBox.Ok), "a janela precisa do botão de confirmar")
        self.assertIsNotNone(buttons.button(qt.QDialogButtonBox.Cancel))
        buttons.button(qt.QDialogButtonBox.Ok).click()
        self.assertEqual(dialog.result(), qt.QDialog.Accepted)
        dialog.deleteLater()

        sceneObject = self.widget.createMiniImplant(8.0, 2.0, 1.5, voxel=0.05)
        self.assertIs(self.logic.active, sceneObject)
        self.assertFalse(sceneObject.locked)
        self.assertEqual(sceneObject.name, miniImplantName(8.0, 2.0, 1.5))
        self.assertEqual(sceneObject.modelNode.GetAttribute(ATTR_CUSTOM), "8 2 1.5")
        self.assertEqual(openEdgeCount(sceneObject.modelNode.GetPolyData()), 0, "malha fechada")
        self.assertIsNone(sceneObject.modelNode.GetPolyData().GetPointData().GetScalars(), "cor própria, não por valor")
        self.assertAlmostEqual(sceneObject.length, 8.0 + 2.0 + HEAD_HEIGHT, delta=0.15)
        self.assertAlmostEqual(sceneObject.diameter, 2 * HEAD_FLANGE_RADIUS, delta=0.15)
        self.assertClose(sceneObject.pivotWorld(), self.logic.slicesCrossing(), 1e-6)
        self.assertGreater(float(sceneObject.frameMatrix()[:3, 2] @ [0, 0, 1]) ** 2, 0.99, "longo eixo em pé")
        self.assertEqual(self.widget.lastCustomSize(), (8.0, 2.0, 1.5))
        self.assertEqual(self.treeItem(sceneObject).text(0), sceneObject.name)
        second = self.widget.createMiniImplant(8.0, 2.0, 1.5, voxel=0.05)
        self.assertEqual(second.name, miniImplantName(8.0, 2.0, 1.5) + " (2)")
        # O fio 0,019 x 0,025" passa pela fenda da cabeça (medido no desenho, sem a malha).
        zCenter = 8.0 + 2.0 + HEAD_FLANGE_HEIGHT + HEAD_KEY_HEIGHT / 2
        ys, zs = np.meshgrid(np.linspace(-0.3175, 0.3175, 15), np.linspace(zCenter - 0.2415, zCenter + 0.2415, 15))
        for x in np.linspace(-1.3, 1.3, 9):
            field = _miniImplantField(np.full_like(ys, x), ys, zs, 8.0, 2.0, 1.5)
            self.assertGreater(float(field.min()), 0.03, "o fio não pode tocar a cabeça")

    def testResizeMiniImplant(self):
        sceneObject = self.widget.createMiniImplant(8.0, 2.0, 1.5, voxel=0.05)
        self.assertTrue(self.widget.resizeButton.enabled)
        sceneObject.rotate([1.0, 0.3, 0.0], 0.4)
        sceneObject.translate([2.0, -1.0, 3.0])
        self.logic.setShowMargin(sceneObject, True)
        boneEntry = transformPoint(sceneObject.matrix(), [0.0, 0.0, 8.0])  # fim da rosca, início do transmucoso
        rotation = sceneObject.matrix()[:3, :3].copy()

        dialog, boxes, buttons = self.widget.makeCreateDialog(sceneObject.customSize(), resize=True)
        self.assertEqual(tuple(box.value for box in boxes), (8.0, 2.0, 1.5), "a janela abre com as medidas atuais")
        dialog.deleteLater()

        self.assertTrue(self.widget.resizeMiniImplant(sceneObject, 10.0, 3.0, 2.0, voxel=0.05))
        self.assertEqual(sceneObject.name, miniImplantName(10.0, 3.0, 2.0))
        self.assertEqual(sceneObject.customSize(), (10.0, 3.0, 2.0))
        self.assertEqual(self.treeItem(sceneObject).text(0), sceneObject.name)
        self.assertAlmostEqual(sceneObject.length, 10.0 + 3.0 + HEAD_HEIGHT, delta=0.15)
        self.assertClose(sceneObject.matrix()[:3, :3], rotation, 1e-9, "a inclinação não muda")
        self.assertClose(transformPoint(sceneObject.matrix(), [0.0, 0.0, 10.0]), boneEntry, 1e-6,
                         "a entrada no osso fica no mesmo lugar")
        self.assertClose(sceneObject.pivot, sceneObject.center, 1e-9)
        self.assertEqual(openEdgeCount(sceneObject.modelNode.GetPolyData()), 0)
        bounds = np.array(sceneObject.marginSurface().GetBounds())
        self.assertAlmostEqual(bounds[5] - bounds[4], sceneObject.length + 2 * SAFETY_MARGIN, delta=0.3,
                               msg="a margem é refeita com a nova medida")

        sceneObject.modelNode.SetName("Mini-implante Ø2 × 10 mm (transm. 3 mm)")  # nome da primeira versão
        self.widget.resizeMiniImplant(sceneObject, 10.0, 3.0, 2.0, voxel=0.05)
        self.assertEqual(sceneObject.name, miniImplantName(10.0, 3.0, 2.0))

        # Nome escolhido pela pessoa é mantido.
        sceneObject.modelNode.SetName("mini-implante do canino")
        self.widget.resizeMiniImplant(sceneObject, 6.0, 1.0, 1.3, voxel=0.05)
        self.assertEqual(sceneObject.name, "mini-implante do canino")

        # Travado ou STL de fora: não muda.
        self.widget.setLocked(sceneObject, True)
        self.assertFalse(self.widget.resizeButton.enabled)
        self.assertFalse(self.logic.resizeMiniImplant(sceneObject, 8.0, 2.0, 1.5, voxel=0.05))
        other = self.add()
        self.assertFalse(self.widget.resizeButton.enabled)
        self.assertFalse(self.logic.resizeMiniImplant(other, 8.0, 2.0, 1.5, voxel=0.05))

    def testMiniImplantColors(self):
        palette = [color for _name, color in MINI_IMPLANT_COLORS]
        first, second, third = self.add(), self.add(), self.add()
        for sceneObject, color in zip((first, second, third), palette):
            self.assertClose(sceneObject.color(), color, 1e-6)
        self.assertClose(palette[0], (0.80, 0.82, 0.86), 1e-9)  # cinza, ciano, laranja, roxo, rosa...
        copy = self.logic.duplicate(third)
        self.assertClose(copy.color(), palette[3], 1e-6, "a cópia ganha a cor seguinte")
        self.assertClose(third.color(), palette[2], 1e-6, "o original não muda")

        # Quadradinho da lista: menu com a paleta e "Outra cor...".
        self.widget.clickColumn(second, COLUMN_COLOR)
        menu = self.widget.colorMenu
        buttons = [button for button in menu.findChildren(qt.QToolButton) if button.objectName.startswith("Color")]
        self.assertEqual(len(buttons), len(palette))
        self.assertTrue(menu.findChild(qt.QToolButton, "ColorCyan").checked, "a cor atual aparece marcada")
        self.assertIsNotNone(menu.findChild(qt.QPushButton, "OtherColor"))
        menu.findChild(qt.QToolButton, "ColorPink").click()
        slicer.app.processEvents()
        self.assertClose(second.color(), palette[4], 1e-6)
        self.assertClose(second.modelNode.GetDisplayNode().GetColor(), palette[4], 1e-6, "vale no 3D e nos cortes")
        item = self.treeItem(second)
        self.assertFalse(item.icon(COLUMN_COLOR).isNull())

        self.widget._onUndo()
        self.assertClose(second.color(), palette[1], 1e-6, "trocar a cor entra no desfazer")
        self.widget._onRedo()
        self.assertClose(second.color(), palette[4], 1e-6)

        # Uma cor que ficou livre é a próxima a ser usada.
        self.logic.remove(first)
        self.assertClose(self.add().color(), palette[0], 1e-6)

    def testMeasureIcon(self):
        self.assertFalse(qt.QIcon(SLICER_RULER_ICON).isNull(), "a régua do Slicer existe")
        self.assertFalse(self.widget.measureButton.icon.isNull())

    def testVolumeRendering(self):
        widget = self.widget
        voxels = slicer.util.arrayFromVolume(self.volume)
        voxels[0, 0, 0], voxels[0, 0, 1] = -1000, 3095  # faixa de valores de um exame real
        slicer.util.arrayFromVolumeModified(self.volume)
        self.assertIsNone(self.logic.volumeRenderingNode(self.volume), "sem renderização até a pessoa ligar")
        self.assertFalse(widget.volumeRenderingCheck.checked)
        self.assertFalse(widget.presetWidget.enabled)

        widget.volumeRenderingCheck.checked = True
        displayNode = self.logic.volumeRenderingNode(self.volume)
        self.assertIsNotNone(displayNode)
        self.assertTrue(displayNode.GetVisibility())
        propertyNode = displayNode.GetVolumePropertyNode()
        self.assertIs(widget.presetWidget.mrmlVolumePropertyNode(), propertyNode)
        self.assertTrue(widget.presetWidget.enabled)

        def firstPoint():
            node = [0.0] * 4
            propertyNode.GetVolumeProperty().GetScalarOpacity().GetNodeValue(1, node)
            return node[0]

        before = firstPoint()
        slider = widget.shiftSlider
        self.assertTrue(slider.enabled)
        slider.value = slider.value + 0.25 * (slider.maximum - slider.minimum)
        slicer.app.processEvents()
        self.assertGreater(firstPoint(), before + 1.0, "a barra Shift desloca a curva")

        # Enquanto a barra anda, a curva nunca fica vazia (vazia, a vista pisca preto)
        # e a tomografia é avisada uma vez só por movimento.
        sizes, notices = [], []
        opacityFunction = propertyNode.GetVolumeProperty().GetScalarOpacity()
        colorFunction = propertyNode.GetVolumeProperty().GetRGBTransferFunction()
        watchers = [
            (opacityFunction, opacityFunction.AddObserver(vtk.vtkCommand.ModifiedEvent,
                                                          lambda *_: sizes.append(opacityFunction.GetSize()))),
            (colorFunction, colorFunction.AddObserver(vtk.vtkCommand.ModifiedEvent,
                                                      lambda *_: sizes.append(colorFunction.GetSize()))),
            (propertyNode, propertyNode.AddObserver(vtk.vtkCommand.ModifiedEvent, lambda *_: notices.append(1))),
        ]
        counts = (opacityFunction.GetSize(), colorFunction.GetSize())
        for value in (slider.value + 300.0, slider.value - 900.0):
            notices.clear()
            slider.value = value
            self.assertLessEqual(len(notices), 1, "um aviso por movimento")
        for watched, tag in watchers:
            watched.RemoveObserver(tag)
        self.assertTrue(sizes)
        self.assertGreaterEqual(min(sizes), min(counts), "a curva nunca fica vazia")
        self.assertEqual((opacityFunction.GetSize(), colorFunction.GetSize()), counts)
        self.assertEqual(widget.presetWidget.currentNode().GetName(), VOLUME_RENDERING_PRESET)

        other = slicer.modules.volumerendering.logic().GetPresetByName("CT-AAA")
        widget.presetWidget.setCurrentNode(other)
        slicer.app.processEvents()
        node = [0.0] * 4
        other.GetVolumeProperty().GetScalarOpacity().GetNodeValue(1, node)
        self.assertAlmostEqual(firstPoint(), node[0], delta=1e-3, msg="trocar o preset aplica as curvas dele")

        # A barra precisa chegar aos extremos: tudo some de um lado e tudo aparece do outro.
        low, high = self.volume.GetImageData().GetScalarRange()
        opacity = propertyNode.GetVolumeProperty().GetScalarOpacity
        for name in ("CT-AAA2", "CT-Bone"):
            widget.presetWidget.setCurrentNode(slicer.modules.volumerendering.logic().GetPresetByName(name))
            slicer.app.processEvents()
            slider.value = slider.maximum
            slicer.app.processEvents()
            self.assertEqual(opacity().GetValue(high), 0.0, f"{name}: no máximo, o osso some por completo")
            widget._refreshVolumeRendering()
            self.assertEqual(slider.value, slider.maximum, "atualizar o painel não mexe na barra")
            slider.value = slider.minimum
            slicer.app.processEvents()
            self.assertGreater(opacity().GetValue(low), 0.0)

        widget.volumeRenderingCheck.checked = False
        self.assertFalse(displayNode.GetVisibility())
        self.assertFalse(widget.presetWidget.enabled)

        # Ligado pelo módulo Volume Rendering: o painel acompanha ao voltar ao módulo.
        displayNode.SetVisibility(True)
        widget.enter()
        self.assertTrue(widget.volumeRenderingCheck.checked)

    def placeSlices(self, point):
        for view in self.logic.views2D.values():
            view.sliceNode.JumpSliceByOffsetting(*point)

    def testNewMiniImplantEntersAtSlices(self):
        point = np.array([6.0, -7.0, 8.0])
        for mode in (SLICES_STILL, SLICES_FOLLOW, SLICES_ALIGN):
            self.logic.setSlicesMode(mode)
            self.placeSlices(point)
            self.assertClose(self.logic.slicesCrossing(), point, 1e-6)
            sceneObject = self.widget.createMiniImplant(6.0, 1.0, 1.5, voxel=0.08)
            self.assertClose(sceneObject.pivotWorld(), point, 1e-6, f"entra onde os cortes se cruzam ({mode})")
            self.assertClose(self.logic.slicesCrossing(), point, 1e-6, f"os cortes não saem do lugar ({mode})")
            self.logic.remove(sceneObject)

    def testStlKeepsFilePositionAndLocks(self):
        self.logic.setSlicesMode(SLICES_FOLLOW)
        point = np.array([6.0, -7.0, 8.0])

        def add(name, polyData):
            path = os.path.join(slicer.app.temporaryPath, name)
            writer = vtk.vtkSTLWriter()
            writer.SetFileName(path)
            writer.SetInputData(polyData)
            writer.Write()
            self.placeSlices(point)
            return self.widget.addFiles([path])[0]

        def cube(size, center):
            source = vtk.vtkCubeSource()
            source.SetXLength(size[0]), source.SetYLength(size[1]), source.SetZLength(size[2])
            source.SetCenter(*center)
            triangles = vtk.vtkTriangleFilter()
            triangles.SetInputConnection(source.GetOutputPort())
            triangles.Update()
            return triangles.GetOutput()

        catalog = add("catalogo.stl", cube((3, 3, 12), (0, 0, 6)))
        self.assertClose(catalog.matrix(), np.eye(4), 1e-12, "STL sempre entra na posição do arquivo")
        arch = add("maxila.stl", cube((60, 50, 20), (0, 0, 0)))
        self.assertClose(arch.matrix(), np.eye(4), 1e-12, "a maxila fica na posição do arquivo")
        self.assertTrue(arch.locked, "objeto grande entra travado")
        self.assertEqual(self.treeItem(arch).checkState(COLUMN_LOCKED), qt.Qt.Checked)
        self.assertTrue(arch.visibleInSlices(), "travado, mas com o contorno nos cortes")
        self.assertFalse(catalog.locked)
        self.widget.setLocked(arch, False)
        self.assertTrue(arch.movable(), "destravar libera o movimento")
        placed = add("posicionado.stl", cube((3, 3, 12), (20, 15, 10)))
        self.assertClose(placed.matrix(), np.eye(4), 1e-12, "peça já posicionada não sai do lugar")

    def test3DShiftRing(self):
        sceneObject = self.add()
        view = self.view3D()
        button = self.widget.resetGridButton
        self.assertTrue(button.isHidden(), "grade no lugar: sem o botão de voltar")
        matrix = sceneObject.matrix()
        frame = sceneObject.frameMatrix(grid=True)
        pivot, axis, longAxis = frame[:3, 3], frame[:3, 0], frame[:3, 2]
        grab = pivot + RING_RADIUS * sceneObject.length * longAxis
        start = self.logic._project(view, grab)
        direction = self.logic._project(view, grab + np.cross(axis, grab - pivot) * 0.01) - start
        self.mouse(view.interactor, start, start + direction / np.linalg.norm(direction) * 30, shift=True)
        turned = sceneObject.frameMatrix(grid=True)
        self.assertClose(sceneObject.matrix(), matrix, 1e-12, "Shift + círculo não pode girar o objeto")
        self.assertClose(turned[:3, 0], axis, 1e-6)
        self.assertClose(turned[:3, 3], pivot, 1e-6)
        self.assertGreater(float(np.degrees(np.arccos(np.clip(turned[:3, 2] @ longAxis, -1, 1)))), 1.0)
        self.assertClose(turned[:3, :3].T @ turned[:3, :3], np.eye(3), 1e-9)
        self.assertClose(sceneObject.frameMatrix()[:3, 2], longAxis, 1e-9, "o longo eixo do objeto é o mesmo")
        self.assertFalse(button.isHidden(), "grade fora do lugar: aparece o botão de voltar")

        # A seta passa a mover o objeto na direção da grade girada.
        before = sceneObject.pivotWorld()
        point = turned[:3, 3] + turned[:3, 2] * MOVE_ARROW_POSITION * sceneObject.length
        start = self.logic._project(view, point)
        toward = self.logic._project(view, point + turned[:3, 2]) - start
        self.mouse(view.interactor, start, start + toward / np.linalg.norm(toward) * 30)
        moved = sceneObject.pivotWorld() - before
        self.assertGreater(float(moved @ turned[:3, 2]), 0.1)
        self.assertClose(moved, turned[:3, 2] * float(moved @ turned[:3, 2]), 1e-6)

        button.click()
        self.assertClose(sceneObject.frameMatrix(grid=True), sceneObject.frameMatrix(), 1e-9)
        self.assertTrue(button.isHidden())

    def testSizeDrawing(self):
        dialog, boxes, _buttons = self.widget.makeCreateDialog((8.0, 2.0, 1.5))
        drawing = dialog.findChild(qt.QLabel, "MiniImplantDrawing")

        def pixels():
            image = drawing.pixmap.toImage()
            return [image.pixel(x, y) for x in range(0, image.width(), 3) for y in range(0, image.height(), 3)]

        first = pixels()
        self.assertGreater(len(set(first)), 10, "o desenho não pode estar vazio")
        boxes[0].setValue(12.0)
        longer = pixels()
        self.assertNotEqual(first, longer, "o desenho acompanha os números")
        boxes[1].setValue(0.0)  # sem transmucoso também precisa desenhar
        self.assertNotEqual(longer, pixels())
        dialog.reject()
        dialog.deleteLater()

        heights = [(miniImplantPicture(length, 2.0, 1.5)[..., 3] > 0).any(axis=1).sum() for length in (8.0, 10.0)]
        self.assertAlmostEqual((heights[1] - heights[0]) * DRAWING_VOXEL, 2.0, delta=0.11)

    def testDataProbe(self):
        probe = self.widget._dataProbe()
        self.assertTrue(probe.isHidden(), "escondido com o módulo aberto")
        slicer.util.selectModule("Data")
        slicer.app.processEvents()
        self.assertFalse(probe.isHidden(), "volta ao sair do módulo")
        slicer.util.selectModule("TADPositioner")
        slicer.app.processEvents()
        self.assertTrue(probe.isHidden())

    def testUndoMovements(self):
        sceneObject = self.add()
        logic = self.logic
        logic.clearHistory()
        self.assertFalse(self.widget.undoButton.enabled)
        start = sceneObject.matrix()
        view = self.view3D()
        self.arrowDrag(view, sceneObject, "move", MOVE_ARROW_POSITION)
        dragged = sceneObject.matrix()
        self.assertGreater(np.linalg.norm(dragged - start), 0.1)
        self.assertEqual(len(logic.undoSteps), 1, "um arraste inteiro é um passo só")
        self.arrowDrag(view, sceneObject, "move", MOVE_ARROW_POSITION, shift=True)
        self.assertTrue(sceneObject.gridMoved())
        sceneObject.modelNode.GetDisplayNode().SetColor(0.1, 0.2, 0.3)
        logic.bringToSliceCenter(sceneObject)
        self.assertEqual(len(logic.undoSteps), 3)

        self.widget.undoButton.click()
        self.assertClose(sceneObject.matrix(), dragged, 1e-9, "desfaz o trazer para o centro")
        self.assertTrue(sceneObject.gridMoved())
        self.widget.undoButton.click()
        self.assertFalse(sceneObject.gridMoved(), "desfaz o Shift + seta")
        self.widget.undoButton.click()
        self.assertClose(sceneObject.matrix(), start, 1e-9, "desfaz o arraste")
        self.assertFalse(self.widget.undoButton.enabled)
        self.assertFalse(logic.undo())
        self.assertClose(sceneObject.modelNode.GetDisplayNode().GetColor(), (0.1, 0.2, 0.3), 1e-9)

        for _index in range(3):
            self.widget.redoButton.click()
        self.assertClose(sceneObject.pivotWorld(), logic.sliceCenter(), 1e-4)
        self.assertFalse(self.widget.redoButton.enabled)
        logic.undo()
        logic.setLocked(sceneObject, True)
        self.assertFalse(self.widget.redoButton.enabled, "uma ação nova encerra o refazer")
        logic.undo()
        self.assertFalse(sceneObject.locked)

        # Um clique sem arrastar não vira passo.
        count = len(logic.undoSteps)
        point = logic._project(view, sceneObject.frameMatrix(grid=True)[:3, 3]
                               + sceneObject.frameMatrix(grid=True)[:3, 2] * MOVE_ARROW_POSITION * sceneObject.length)
        self.mouse(view.interactor, point, point)
        self.assertEqual(len(logic.undoSteps), count)

    def testUndoResize(self):
        sceneObject = self.widget.createMiniImplant(8.0, 2.0, 1.5, voxel=0.08)
        sceneObject.rotate([1.0, 0.3, 0.0], 0.4)
        self.logic.setShowMargin(sceneObject, True)
        margin = sceneObject.marginSurface()
        surface, matrix = sceneObject.modelNode.GetPolyData(), sceneObject.matrix()
        self.widget.resizeMiniImplant(sceneObject, 10.0, 3.0, 2.0, voxel=0.08)
        resized = sceneObject.matrix()
        self.widget._onUndo()
        self.assertIs(sceneObject.modelNode.GetPolyData(), surface, "volta sem gerar de novo")
        self.assertIs(sceneObject.marginSurface(), margin)
        self.assertEqual(sceneObject.customSize(), (8.0, 2.0, 1.5))
        self.assertEqual(sceneObject.name, miniImplantName(8.0, 2.0, 1.5))
        self.assertEqual(self.treeItem(sceneObject).text(0), sceneObject.name)
        self.assertClose(sceneObject.matrix(), matrix, 1e-9)
        self.assertFalse(sceneObject.gridMoved())
        self.widget._onRedo()
        self.assertEqual(sceneObject.customSize(), (10.0, 3.0, 2.0))
        self.assertClose(sceneObject.matrix(), resized, 1e-9)
        self.assertAlmostEqual(sceneObject.length, 10.0 + 3.0 + HEAD_HEIGHT, delta=0.2)

    def testUndoRemoveAndCreate(self):
        first = self.add()
        second = self.logic.duplicate(first)
        self.logic.setShowMargin(first, True)
        first.modelNode.GetDisplayNode().SetColor(0.1, 0.2, 0.3)
        self.logic.setActive(first)
        matrix, identifier, length = first.matrix(), first.identifier, first.length
        self.logic.remove(first)
        self.render()
        self.assertEqual(len(self.logic.objects), 1)

        self.widget._onUndo()
        self.render()
        self.assertEqual([item.name for item in self.logic.objects], ["mini_implante_teste", "mini_implante_teste (2)"])
        back = self.logic.objects[0]
        self.assertEqual(back.identifier, identifier)
        self.assertClose(back.matrix(), matrix, 1e-9)
        self.assertAlmostEqual(back.length, length, delta=1e-6)
        self.assertTrue(back.showMargin)
        self.assertTrue(back.movable())
        self.assertTrue(back.visibleInSlices())
        self.assertClose(back.modelNode.GetDisplayNode().GetColor(), (0.1, 0.2, 0.3), 1e-9)
        self.assertEqual(back.modelNode.GetAttribute(ATTR_FILE), self.stlPath)
        self.assertEqual(self.widget.tree.topLevelItemCount, 2)

        self.widget._onUndo()  # desfaz a duplicação
        self.render()
        self.assertEqual([item.name for item in self.logic.objects], ["mini_implante_teste"])
        self.assertIsNone(second.modelNode.GetScene())
        self.assertIs(self.logic.active, self.logic.objects[0], "o que sobrou fica selecionado")
        self.widget._onUndo()  # o trazer para o centro, feito antes de apagar, vale no objeto recriado
        self.assertGreater(np.linalg.norm(self.logic.objects[0].matrix() - matrix), 0.1)
        for _index in range(3):
            self.widget._onRedo()
        self.render()
        self.assertEqual([item.name for item in self.logic.objects], ["mini_implante_teste (2)"])
        own = [node for node in slicer.util.getNodesByClass("vtkMRMLLinearTransformNode") if node.GetAttribute(ATTR_TRANSFORM)]
        self.assertEqual(len(own), 1, "sem transformações sobrando")

    def testUndoKeepsOutsideChanges(self):
        sceneObject = self.add()
        outside = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLModelNode", "de fora")
        polyData = vtk.vtkPolyData()
        polyData.DeepCopy(sceneObject.modelNode.GetPolyData())
        outside.SetAndObservePolyData(polyData)
        outside.CreateDefaultDisplayNodes()
        self.render()
        self.assertEqual(len(self.logic.objects), 2)
        while self.logic.undo():
            pass
        self.render()
        self.assertIsNotNone(outside.GetScene(), "o que entrou por fora do módulo não é desfeito")
        self.assertEqual([item.name for item in self.logic.objects], ["de fora"])
        self.logic.redo()
        self.render()
        slicer.mrmlScene.RemoveNode(self.logic.objects[0].modelNode)
        self.render()
        while self.logic.undo():
            pass
        while self.logic.redo():
            pass
        self.assertEqual([item.name for item in self.logic.objects], ["de fora"], "apagado por fora não volta")

    def testUndoShortcut(self):
        mainWindow = slicer.util.mainWindow()
        action = slicer.util.findChild(mainWindow, "EditUndoAction")
        self.assertEqual(action.shortcut.toString(), "", "com o módulo aberto, o atalho é dele")
        self.assertTrue(all(shortcut.enabled for shortcut in self.widget.shortcuts))
        sceneObject = self.add()
        before = sceneObject.matrix()
        self.logic.setSlicesMode(SLICES_STILL)
        with self.logic.step():
            sceneObject.translate([1.0, 2.0, 3.0])
        self.widget.shortcuts[0].activated.emit()
        self.assertClose(sceneObject.matrix(), before, 1e-9)
        slicer.util.selectModule("Data")
        slicer.app.processEvents()
        self.assertEqual(action.shortcut.toString(), "Ctrl+Z", "ao sair, volta para o Slicer")
        self.assertFalse(any(shortcut.enabled for shortcut in self.widget.shortcuts))
        slicer.util.selectModule("TADPositioner")
        slicer.app.processEvents()
        self.assertEqual(action.shortcut.toString(), "")
