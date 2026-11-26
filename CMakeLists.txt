cmake_minimum_required(VERSION 3.16.3...3.19.7 FATAL_ERROR)

project(TADPositioner)

set(EXTENSION_HOMEPAGE "https://github.com/AlanCLins/SlicerTADPositioner")
set(EXTENSION_CATEGORY "Orthodontics")
set(EXTENSION_CONTRIBUTORS "Alan Camara Lins (Brazil, Instagram @alancamaralins)")
set(EXTENSION_DESCRIPTION "Position mini-implants (TADs, temporary anchorage devices) and other 3D models (STL, PLY, OBJ) on CT scans, with easy handles in the 3D view and in the slice views.")
set(EXTENSION_ICONURL "https://raw.githubusercontent.com/AlanCLins/SlicerTADPositioner/main/TADPositioner.png")
set(EXTENSION_SCREENSHOTURLS "https://raw.githubusercontent.com/AlanCLins/SlicerTADPositioner/main/Screenshots/1.png")
set(EXTENSION_DEPENDS "NA")

find_package(Slicer REQUIRED)
include(${Slicer_USE_FILE})

add_subdirectory(TADPositioner)

include(${Slicer_EXTENSION_GENERATE_CONFIG})
include(${Slicer_EXTENSION_CPACK})
