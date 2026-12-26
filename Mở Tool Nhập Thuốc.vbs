Set WshShell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
batName = "M" & ChrW(&H1EDF) & " Tool Nh" & ChrW(&H1EAD) & "p Thu" & ChrW(&H1ED1) & "c.bat"
batPath = Chr(34) & scriptDir & "\" & batName & Chr(34)
WshShell.Run batPath, 0, False
