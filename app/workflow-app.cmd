@echo off
setlocal
set "PYTHONPATH=%~dp0src;%PYTHONPATH%"
if defined WORKFLOW_PYTHON goto use_workflow_python
where python >nul 2>nul
if not errorlevel 1 goto use_python
py -3 -m workflow_app %*
exit /b %ERRORLEVEL%
:use_python
python -m workflow_app %*
exit /b %ERRORLEVEL%
:use_workflow_python
"%WORKFLOW_PYTHON%" -m workflow_app %*
exit /b %ERRORLEVEL%
