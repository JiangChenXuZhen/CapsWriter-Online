' 无黑窗口启动并最小化到托盘（可放进 shell:startup 开机自启；界面「设置」里也有开机自启开关）
Set fso = CreateObject("Scripting.FileSystemObject")
Set ws = CreateObject("Wscript.Shell")
ws.CurrentDirectory = fso.GetParentFolderName(WScript.ScriptFullName)
If fso.FileExists(".venv\Scripts\pythonw.exe") Then
    ws.Run """.venv\Scripts\pythonw.exe"" start_client.py --minimized", 0, False
Else
    ws.Run "pythonw start_client.py --minimized", 0, False
End If
