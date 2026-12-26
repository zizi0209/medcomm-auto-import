Set WshShell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
batPath = Chr(34) & scriptDir & "\app\start_server.bat" & Chr(34)
WshShell.Run batPath, 0, False
