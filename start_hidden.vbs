' Starts Shadowing Studio with the regular python (same as start_debug.bat) but without a visible console window.
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
sh.CurrentDirectory = fso.GetParentFolderName(WScript.ScriptFullName)
sh.Run "cmd /c python shadowing_gui.py || py shadowing_gui.py", 0, False
