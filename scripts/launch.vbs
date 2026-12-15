' Lance Pnakotus sans fenêtre de console (appelé par Pnakotus.bat et le raccourci Pnakotus.lnk).
Set fso = CreateObject("Scripting.FileSystemObject")
Set shell = CreateObject("WScript.Shell")
root = fso.GetParentFolderName(fso.GetParentFolderName(WScript.ScriptFullName))
shell.CurrentDirectory = root
shell.Environment("PROCESS")("PNAKOTUS_ROOT") = root
shell.Environment("PROCESS")("PYTHONPATH") = root

pythonw = root & "\.venv\Scripts\pythonw.exe"
python = root & "\.venv\Scripts\python.exe"

If Not fso.FileExists(python) And Not fso.FileExists(pythonw) Then
    MsgBox "Pnakotus n'est pas encore installé." & vbCrLf & vbCrLf & _
           "Double-cliquez d'abord sur « Installer Pnakotus.bat »." , vbExclamation, "Pnakotus"
    WScript.Quit 1
End If

If fso.FileExists(pythonw) Then
    cmd = """" & pythonw & """ -m pnakotus"
Else
    cmd = """" & python & """ -m pnakotus"
End If
shell.Run cmd, 0, False
