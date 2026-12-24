' Starts ClipVault silently in the background on Windows (no console window)
Set objShell = CreateObject("WScript.Shell")
strDir = CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName)
objShell.CurrentDirectory = strDir
objShell.Run "pythonw.exe """ & strDir & "\app.py"" --no-window", 0, False
