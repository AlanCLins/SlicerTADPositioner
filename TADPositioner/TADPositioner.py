"""TAD Positioner: positions mini-implants (TADs) and other 3D models (STL, PLY, OBJ) on CT scans in 3D Slicer."""

import datetime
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
ATTR_TRANSFORM = "MiniImplantes.Transformacao"

SETTING_ADD_FOLDER = "MiniImplantes/UltimaPastaAdicionar"
SETTING_PLAN_FOLDER = "MiniImplantes/UltimaPastaPlanejamento"

COLOR_ACTIVE_2D = (0.90, 0.13, 0.13)
COLOR_OTHERS_2D = (0.55, 0.80, 1.00)
COLOR_HIGHLIGHT = (1.00, 1.00, 1.00)
COLOR_RING_2D = (0.20, 0.55, 1.00)
AXIS_COLORS = ((1.00, 0.80, 0.10), (0.20, 0.85, 0.30), (0.20, 0.50, 1.00))  # X, Y, longo eixo

SLOW_FACTOR = 0.2
ACTIVE_CONTOUR_EXTRA = 2  # espessura a mais do contorno do objeto selecionado nos cortes

SLICES_FOLLOW = "follow"
SLICES_ALIGN = "align"
SLICES_STILL = "still"

# Proporções dos controles em relação ao comprimento do objeto.
HANDLE_SCALE = 0.9  # tamanho geral dos controles da vista 3D
RING_RADIUS = 0.75 * HANDLE_SCALE
PIVOT_ARROW_POSITION = 0.95 * HANDLE_SCALE
MOVE_ARROW_POSITION = 1.20 * HANDLE_SCALE
AXIS_LINE_LENGTH = 1.35 * HANDLE_SCALE
SLICE_RING_RADIUS = 0.75  # círculo azul dos cortes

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
            "Locked models do not move. Models that were already in the scene arrive locked.<br>"
            "<b>In the 3D view:</b> the rings rotate; at each end of the axes, the larger arrow "
            "moves the model and the smaller arrow moves only the lines (the rotation center).<br>"
            "<b>In the slice views:</b> drag the center point to move in the plane, drag the blue circle "
            "to rotate and use Shift + click to bring the model to the clicked point.<br>"
            "<b>Option (Mac) or Alt (Windows)</b> makes the movement slower.<br>"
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


def isSceneObject(node):
    """Modelos que aparecem na lista: os visíveis ao usuário e com superfície."""
    if node is None or not node.IsA("vtkMRMLModelNode") or node.GetScene() is None:
        return False
    if node.GetHideFromEditors():
        return False
    polyData = node.GetPolyData()
    return polyData is not None and polyData.GetNumberOfPoints() > 0


class SceneObject:
    """Um objeto da cena (modelo) que o módulo pode mover.

    A posição fica em uma transformação própria do módulo, criada só no primeiro movimento.
    Se o modelo já estava sob outra transformação, ela é mantida acima da do módulo.
    """

    def __init__(self, modelNode):
        self.modelNode = modelNode
        self._geometry = None
        self._pivot = None
        self._obbTree = None
        self._distance = None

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
            stored = self.modelNode.GetAttribute(ATTR_PIVOT)
            try:
                self._pivot = np.array([float(value) for value in stored.split()]) if stored else None
            except ValueError:
                self._pivot = None
            if self._pivot is None or self._pivot.shape != (3,):
                self._pivot = self._geometry[0].copy()
        return self._geometry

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

    def frameMatrix(self):
        """Referencial dos controles (eixos + centro do giro) em coordenadas do exame."""
        frame = np.eye(4)
        frame[:3, :3] = self.axes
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

    # -------------------------------------------------- seleção pelo mouse

    def rayHits(self, start, end):
        if self._obbTree is None:
            self._obbTree = vtk.vtkOBBTree()
            self._obbTree.SetDataSet(self.modelNode.GetPolyData())
            self._obbTree.BuildLocator()
        inverse = np.linalg.inv(self.matrix())
        points = vtk.vtkPoints()
        self._obbTree.IntersectWithLine(
            transformPoint(inverse, start).tolist(), transformPoint(inverse, end).tolist(), points, None
        )
        return points.GetNumberOfPoints() > 0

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
        return (self.circle, self.point, self.others)


def devicePixelRatio(view):
    width = view.width
    if not width:
        return 1.0
    return max(1.0, view.renderWindow().GetSize()[0] / float(width))


class TADPositionerLogic(ScriptedLoadableModuleLogic):
    """Mantém os objetos da cena e trata a interação com o mouse nas vistas."""

    def __init__(self):
        ScriptedLoadableModuleLogic.__init__(self)
        self.objects = []
        self.active = None
        self.adjustEnabled = True
        self.showInSlices = True
        self.slicesMode = SLICES_FOLLOW
        self.onActiveChanged = None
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

    def _register(self, modelNode, locked, showContour=False):
        sceneObject = SceneObject(modelNode)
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
                changed = True
        known = {id(sceneObject.modelNode) for sceneObject in self.objects}
        for modelNode in slicer.util.getNodesByClass("vtkMRMLModelNode"):
            if id(modelNode) not in known and isSceneObject(modelNode):
                self._register(modelNode, locked=True)
                changed = True
        if changed:
            self._refreshAll()
        return changed

    def addFromFiles(self, paths):
        """Carrega arquivos na posição gravada neles. Devolve (objetos, erros)."""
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
            added.append(self._register(modelNode, locked=False, showContour=True))
        if added:
            self.setActive(added[-1])
        return added, errors

    def duplicate(self, sceneObject):
        polyData = vtk.vtkPolyData()
        polyData.DeepCopy(sceneObject.modelNode.GetPolyData())
        modelNode = slicer.mrmlScene.AddNewNodeByClass("vtkMRMLModelNode", self.uniqueName(sceneObject.name))
        modelNode.SetAndObservePolyData(polyData)
        modelNode.CreateDefaultDisplayNodes()
        original = sceneObject.modelNode.GetDisplayNode()
        if original is not None:
            modelNode.GetDisplayNode().CopyContent(original)
        path = sceneObject.modelNode.GetAttribute(ATTR_FILE)
        if path:
            modelNode.SetAttribute(ATTR_FILE, path)
        copy = self._register(modelNode, locked=False, showContour=True)
        copy.setMatrix(sceneObject.matrix())
        copy.pivot = sceneObject.pivot
        # A cópia surge ao lado do original para que os dois fiquem visíveis.
        sideways = sceneObject.frameMatrix()[:3, 0]
        copy.translate(sideways * max(2.0 * sceneObject.diameter, 3.0))
        self.setActive(copy)
        return copy

    def remove(self, sceneObject):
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
        if self.drag is not None:
            self.drag = None
        if self.active is sceneObject:
            self.active = None
            if self.onActiveChanged:
                self.onActiveChanged(None)

    def setLocked(self, sceneObject, locked):
        sceneObject.setLocked(locked)
        if locked and self.drag is not None and sceneObject is self.active:
            self.drag = None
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
        for view in self.views2D.values():
            self._updateOverlay(view)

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
            for attribute in (ATTR_LOCKED, ATTR_FILE, ATTR_PIVOT):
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

    def resetPivot(self, sceneObject):
        sceneObject.pivot = sceneObject.center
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
        color = np.array(AXIS_COLORS[key[1]])
        if key[0] == "pivot":  # seta menor em tom mais claro
            color = color + (1.0 - color) * 0.55
        return tuple(color.tolist())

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
        isMove = kind == "move"
        position = MOVE_ARROW_POSITION if isMove else PIVOT_ARROW_POSITION
        cone = vtk.vtkConeSource()
        cone.SetResolution(24)
        cone.SetHeight((0.24 if isMove else 0.14) * HANDLE_SCALE * length)
        cone.SetRadius((0.09 if isMove else 0.05) * HANDLE_SCALE * length)
        cone.SetCenter((directions[axis] * sign * position * length).tolist())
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
                keys.append(("pivot", axis, sign))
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
        show = self.adjustEnabled and self.active is not None and self.active.movable()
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
                slicer.util.vtkMatrixFromArray(self.active.frameMatrix())
            )
        for key, node in self.handleNodes.items():
            display = node.GetDisplayNode()
            display.SetColor(self._handleColor(key))
            display.SetVisibility3D(show)
            display.SetVisibility(show)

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

    def _updateOverlay(self, view):
        visible = self.adjustEnabled and self.showInSlices
        ratio = devicePixelRatio(view.view)
        showActive = False
        if visible and self.active is not None and self.active.movable():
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

    # ------------------------------------------------------------------ cortes: mouse

    def _hit2D(self, view, x, y):
        if not self._activeMovable():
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
        return None

    def _otherAt2D(self, view, x, y):
        """Outro objeto destravado sob o mouse em um corte (pelo ponto central ou pelo contorno)."""
        ratio = devicePixelRatio(view.view)
        world = self._worldFromXY(view, x, y)
        millimetersPerPixel = np.linalg.norm(
            slicer.util.arrayFromVTKMatrix(view.sliceNode.GetXYToRAS())[:3, 0]
        )
        for sceneObject in self._otherMovables():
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
                self.drag = None
                self._afterMove()
            self._consume(view, name)
            return

        if not (self.adjustEnabled and self.showInSlices) or not self._controlsAvailable():
            return

        if name == "press":
            if view.interactor.GetShiftKey() and self._activeMovable():
                self.active.translate(self._worldFromXY(view, x, y) - self.active.pivotWorld())
                self._afterMove()
                self._swallow(view, name)
                return
            hit = self._hit2D(view, x, y)
            if hit:
                self.drag = {"view": view, "kind": hit, "last": (x, y)}
                self._consume(view, name)
                return
            other = self._otherAt2D(view, x, y)
            if other is not None:
                self.setActive(other)
                self._swallow(view, name)
        elif name == "move":
            hover = self._hit2D(view, x, y)
            if hover != view.hover:
                view.hover = hover
                self._updateOverlay(view)

    def _drag2D(self, view, x, y):
        if not self._activeMovable():
            return
        lastX, lastY = self.drag["last"]
        stepX, stepY = self._dragStep(view, x, y)
        previous = self._worldFromXY(view, lastX, lastY)
        current = self._worldFromXY(view, lastX + stepX, lastY + stepY)
        if self.drag["kind"] == "point":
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
        if not self._activeMovable():
            return None
        ratio = devicePixelRatio(view.view)
        mouse = np.array([x, y], dtype=float)
        frame = self.active.frameMatrix()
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
                for kind, position, limit in (
                    ("move", MOVE_ARROW_POSITION, 12.0),
                    ("pivot", PIVOT_ARROW_POSITION, 9.0),
                ):
                    point = pivot + direction * sign * position * length
                    consider((kind, axis, sign), np.linalg.norm(self._project(view, point) - mouse), point, limit)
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
                self.drag = None
                self._afterMove()
            self._consume(view, name)
            return

        if not self.adjustEnabled or not self._controlsAvailable():
            return

        if name == "press":
            hit = self._hit3D(view, x, y)
            if hit:
                key, grab = hit
                self.drag = {"view": view, "key": key, "grab": grab, "last": (x, y)}
                self._consume(view, name)
                return
            # Só objetos destravados são escolhidos pelo clique: clicar na maxila travada
            # continua girando a câmera normalmente.
            start, end = self._rayFromDisplay(view, x, y)
            for sceneObject in self._otherMovables():
                if sceneObject.rayHits(start, end):
                    self.setActive(sceneObject)
                    self._swallow(view, name)
                    return
        elif name == "move":
            hit = self._hit3D(view, x, y)
            hover = hit[0] if hit else None
            if hover != self.hoverHandle:
                self.hoverHandle = hover
                self._updateHandles()

    def _drag3D(self, view, x, y):
        if not self._activeMovable():
            return
        step = np.array(self._dragStep(view, x, y))
        key = self.drag["key"]
        frame = self.active.frameMatrix()
        axis = frame[:3, key[1]]
        pivot = frame[:3, 3]

        # Rejeita eixos quase apontados para a tela: ali um pixel representaria um salto enorme.
        camera = view.renderer.GetActiveCamera()
        up = np.array(camera.GetViewUp())
        pixelsPerMillimeter = np.linalg.norm(self._project(view, pivot + up) - self._project(view, pivot))
        minimumRate = 0.15 * pixelsPerMillimeter

        if key[0] in ("move", "pivot"):
            rate = self._project(view, pivot + axis) - self._project(view, pivot)
            if np.linalg.norm(rate) < minimumRate:
                return
            millimeters = float(step @ rate / (rate @ rate))
            if key[0] == "move":
                self.active.translate(axis * millimeters)
            else:
                self.active.setPivotWorld(pivot + axis * millimeters)
        else:
            grab = self.drag["grab"]
            tangent = np.cross(axis, grab - pivot)
            epsilon = 0.01
            rate = (self._project(view, grab + tangent * epsilon) - self._project(view, grab)) / epsilon
            minimumAngularRate = minimumRate * np.linalg.norm(tangent)
            if np.linalg.norm(rate) < minimumAngularRate:
                return
            angle = float(step @ rate / (rate @ rate))
            self.active.rotate(axis, angle)
            self.drag["grab"] = transformPoint(
                translationMatrix(pivot) @ rotationMatrix(axis, angle) @ translationMatrix(-pivot), grab
            )
        self._afterMove()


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

        self._buildObjectsSection()
        self._buildAdjustSection()
        self._buildSlicesSection()
        self._buildMeasureSection()
        self._buildPlanningSection()
        self.layout.addStretch(1)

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

    def cleanup(self):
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

        self.addButton = qt.QPushButton(_("Add STL..."))
        self.addButton.toolTip = _("Accepts STL, PLY and OBJ. The model is placed at the position saved in the file.")
        self.addButton.clicked.connect(self._onAdd)
        layout.addWidget(self.addButton)

        self.tree = qt.QTreeWidget()
        self.tree.setColumnCount(2)
        self.tree.setHeaderLabels([_("Model"), _("Locked")])
        self.tree.setRootIsDecorated(False)
        self.tree.setMinimumHeight(110)
        self.tree.header().setStretchLastSection(False)
        self.tree.header().setSectionResizeMode(0, qt.QHeaderView.Stretch)
        self.tree.header().setSectionResizeMode(1, qt.QHeaderView.ResizeToContents)
        self.tree.currentItemChanged.connect(self._onCurrentItemChanged)
        self.tree.itemChanged.connect(self._onItemChanged)
        layout.addWidget(self.tree)

        self.centerButton = qt.QPushButton(_("Bring to slice center"))
        self.centerButton.toolTip = _("Moves the selected model to the center of the axial slice.")
        self.centerButton.clicked.connect(self._onBringToCenter)
        layout.addWidget(self.centerButton)

        row = qt.QHBoxLayout()
        self.duplicateButton = qt.QPushButton(_("Duplicate"))
        self.duplicateButton.clicked.connect(self._onDuplicate)
        row.addWidget(self.duplicateButton)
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
        layout.addWidget(self.adjustButton)

        self.resetPivotButton = qt.QPushButton(_("Reset the rotation center to the middle of the model"))
        self.resetPivotButton.clicked.connect(self._onResetPivot)
        layout.addWidget(self.resetPivotButton)

        hint = qt.QLabel(
            _(
                "<b>3D:</b> rings rotate; the larger arrow moves the model; the smaller arrow moves only the lines.<br>"
                "<b>Slices:</b> the point moves; the blue circle rotates; Shift + click brings the model to the point.<br>"
                "<b>Option (Mac) / Alt (Windows):</b> slower movement. Locked models do not move."
            )
        )
        hint.wordWrap = True
        layout.addWidget(hint)

    def _buildSlicesSection(self):
        section, layout = self._section(_("Slices"))
        self.layout.addWidget(section)

        self.showInSlicesCheck = qt.QCheckBox(_("Show models in the slice views"))
        self.showInSlicesCheck.checked = True
        self.showInSlicesCheck.toggled.connect(self.logic.setShowInSlices)
        layout.addWidget(self.showInSlicesCheck)

        form = qt.QFormLayout()
        self.slicesModeCombo = qt.QComboBox()
        self.slicesModeCombo.addItem(_("Follow the model"), SLICES_FOLLOW)
        self.slicesModeCombo.addItem(_("Align to the long axis"), SLICES_ALIGN)
        self.slicesModeCombo.addItem(_("Stay still"), SLICES_STILL)
        self.slicesModeCombo.currentIndexChanged.connect(self._onSlicesMode)
        form.addRow(_("Slice views should:"), self.slicesModeCombo)
        layout.addLayout(form)

    def _buildMeasureSection(self):
        section, layout = self._section(_("Measurements"))
        self.layout.addWidget(section)

        measure = qt.QPushButton(_("Measure distance (click two points)"))
        measure.clicked.connect(self._onMeasure)
        layout.addWidget(measure)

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
            item = qt.QTreeWidgetItem([sceneObject.name, ""])
            item.setFlags(item.flags() | qt.Qt.ItemIsUserCheckable)
            item.setCheckState(1, qt.Qt.Checked if sceneObject.locked else qt.Qt.Unchecked)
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
        self.removeButton.enabled = active is not None
        self.resetPivotButton.enabled = active is not None
        self.saveButton.enabled = bool(self.logic.objects)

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

    def _onItemChanged(self, item, column):
        if column != 1:
            return
        sceneObject = self._objectForItem(item)
        if sceneObject is None:
            return
        locked = item.checkState(1) == qt.Qt.Checked
        if not locked and not sceneObject.canMove():
            slicer.util.warningDisplay(
                _("“{name}” is under a non-linear transform and cannot be moved by this module.").format(
                    name=sceneObject.name
                )
            )
            wasBlocked = self.tree.blockSignals(True)
            item.setCheckState(1, qt.Qt.Checked)
            self.tree.blockSignals(wasBlocked)
            return
        self.logic.setLocked(sceneObject, locked)
        self._updateButtons()

    def setLocked(self, sceneObject, locked):
        """Mesma ação do quadradinho "Travado" da lista."""
        index = self.logic.objects.index(sceneObject)
        self.tree.topLevelItem(index).setCheckState(1, qt.Qt.Checked if locked else qt.Qt.Unchecked)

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

    def _onResetPivot(self):
        if self.logic.active is not None:
            self.logic.resetPivot(self.logic.active)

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
        if self.measurements:
            self._refreshMeasurements()

    def _onSceneClose(self, _caller=None, _event=None):
        self.syncTimer.stop()
        self.logic.resetAfterSceneClose()
        self.measurements = []
        self.measurementCounter = 0
        self.measureList.clear()
        self._refreshPanel()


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
        self.widget.showInSlicesCheck.checked = True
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
        self.assertEqual(self.treeItem(first).checkState(1), qt.Qt.Unchecked)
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
        self.assertEqual(self.treeItem(sceneObject).checkState(1), qt.Qt.Checked)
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
        self.widget.showInSlicesCheck.checked = False
        self.widget.setLocked(sceneObject, False)
        self.assertFalse(modelNode.GetDisplayNode().GetVisibility2D())
        self.widget.showInSlicesCheck.checked = True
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
        self.widget._onResetPivot()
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

    def arrowDrag(self, view, sceneObject, kind, position, pixels=40, alt=False):
        frame = sceneObject.frameMatrix()
        axis, pivot = frame[:3, 2], frame[:3, 3]
        point = pivot + axis * position * sceneObject.length
        start = self.logic._project(view, point)
        direction = self.logic._project(view, point + axis) - start
        unit = direction / np.linalg.norm(direction)
        hit = self.logic._hit3D(view, *np.round(start))
        self.assertIsNotNone(hit)
        self.assertEqual(hit[0], (kind, 2, 1))
        self.mouse(view.interactor, start, start + unit * pixels, alt=alt)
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
        axis, _ = self.arrowDrag(view, sceneObject, "pivot", PIVOT_ARROW_POSITION)
        self.assertClose(sceneObject.matrix(), matrix, 1e-12, "a seta menor não pode mover o objeto")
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
        self.widget.showInSlicesCheck.checked = False
        slicer.app.processEvents()
        self.assertFalse(red.point.GetVisibility())
        self.assertFalse(red.circle.GetVisibility())
        self.assertFalse(sceneObject.modelNode.GetDisplayNode().GetVisibility2D())
        before = sceneObject.matrix()
        start = self.logic._xyFromWorld(red, sceneObject.pivotWorld())
        self.mouse(red.interactor, start, (start[0] + 30, start[1]))
        self.assertClose(sceneObject.matrix(), before)
        self.widget.showInSlicesCheck.checked = True
        self.assertTrue(sceneObject.modelNode.GetDisplayNode().GetVisibility2D())
        self.assertFalse(other.GetDisplayNode().GetVisibility2D(), "volta ao estado que cada objeto tinha")

    def testSliceModes(self):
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
        locked = self.logic.duplicate(moved)
        self.widget.setLocked(locked, True)
        expected = {item.name: (item.matrix(), item.locked, item.pivot.copy()) for item in self.logic.objects}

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
            matrix, wasLocked, pivot = expected[item.name]
            self.assertClose(item.matrix(), matrix, 1e-4, f"{item.name} deve voltar na mesma posição")
            self.assertEqual(item.locked, wasLocked)
            self.assertClose(item.pivot, pivot, 1e-4)
            self.assertIsNotNone(item.ownTransform())
