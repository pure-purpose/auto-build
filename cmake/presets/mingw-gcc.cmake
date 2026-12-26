# GCC LTO cannot merge ordinary COFF and BigObj inputs. Qt already adds
# this option to some targets, so let CMake deduplicate compile options.
if(PROJECT_IS_TOP_LEVEL AND CMAKE_INTERPROCEDURAL_OPTIMIZATION_RELEASE)
    add_compile_options("$<$<COMPILE_LANGUAGE:C,CXX>:-Wa,-mbig-obj>")
endif()
