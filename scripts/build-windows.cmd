@echo off
setlocal
cd /d "%~dp0.."
python scripts\prepare-remote.py || exit /b 1
set "R=src\fast_ros2_launch\remote"
python -m PyInstaller --clean --noconfirm --onefile --name Fast-ROS2-Launch --paths src --add-data "%R%\agent.py:fast_ros2_launch/remote" --add-data "src\fast_ros2_launch\__init__.py:fast_ros2_launch" --add-data "src\fast_ros2_launch\core\*.py:fast_ros2_launch/core" --add-data "%R%\web:fast_ros2_launch/remote/web" --add-data "%R%\*.tgz:fast_ros2_launch/remote" --add-data "%R%\host_*.py:fast_ros2_launch/remote" scripts\remote-client.py
