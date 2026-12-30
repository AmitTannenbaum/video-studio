' Opens Video Studio with no console window: its own app window only.
' If the libraries are not installed yet, run.bat shows the install progress.
Set fs = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
d = fs.GetParentFolderName(WScript.ScriptFullName)
sh.CurrentDirectory = d
If fs.FileExists(d & "\.venv\Scripts\pythonw.exe") Then
  sh.Run """" & d & "\.venv\Scripts\pythonw.exe"" -m studio", 0, False
Else
  sh.Run """" & d & "\run.bat""", 1, False
End If
