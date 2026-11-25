' Starts Shadowing Studio with the regular python (same as start_debug.bat) but without a visible console window.
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
sh.CurrentDirectory = fso.GetParentFolderName(WScript.ScriptFullName)

' Проверяем, что Python вообще доступен: иначе скрытый запуск молча завершится.
check = sh.Run("cmd /c python -c ""pass"" >nul 2>&1 || py -c ""pass"" >nul 2>&1", 0, True)
If check <> 0 Then
    MsgBox "Python не найден." & vbCrLf & vbCrLf & _
           "Установите Python 3.10 или новее с python.org и при установке отметьте ""Add Python to PATH"".", _
           16, "Shadowing Studio"
    WScript.Quit 1
End If

sh.Run "cmd /c python shadowing_gui.py || py shadowing_gui.py", 0, False
