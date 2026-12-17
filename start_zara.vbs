Set objShell = CreateObject("WScript.Shell")
Set objFSO = CreateObject("Scripting.FileSystemObject")

strRoot = FindZaraRoot(objFSO.GetParentFolderName(WScript.ScriptFullName))

If strRoot = "" Then
	MsgBox "Could not find Zara's workspace. Set ZARA_ROOT to the folder containing tray.py and .venv, or keep start_zara.vbs in that folder.", vbExclamation, "Zara startup"
	WScript.Quit 1
End If

strPython = GetPythonLauncher(strRoot)
strLauncher = objFSO.BuildPath(strRoot, "tray.py")

objShell.CurrentDirectory = strRoot
objShell.Run """" & strPython & """ """ & strLauncher & """", 0, False

Function FindZaraRoot(startFolder)
	Dim folder, parent, candidate, candidates, i
	Dim userProfile, oneDrive
	If startFolder = "" Then startFolder = "."

	userProfile = objShell.ExpandEnvironmentStrings("%USERPROFILE%")
	oneDrive = objShell.ExpandEnvironmentStrings("%OneDrive%")
	If oneDrive = "%OneDrive%" Or oneDrive = "" Then
		oneDrive = userProfile & "\OneDrive"
	End If

	candidates = Array(startFolder, objFSO.GetAbsolutePathName(startFolder), _
		objShell.ExpandEnvironmentStrings("%ZARA_ROOT%"), _
		oneDrive, userProfile, _
		objFSO.BuildPath(oneDrive, "Music\Documents\Desktop\Desktop\Zara"), _
		objFSO.BuildPath(userProfile, "OneDrive\Music\Documents\Desktop\Desktop\Zara"), _
		objFSO.BuildPath(userProfile, "Music\Documents\Desktop\Desktop\Zara"))

	For Each candidate In candidates
		If candidate <> "" Then
			folder = candidate
			For i = 0 To 8
				If IsZaraRoot(folder) Then
					FindZaraRoot = folder
					Exit Function
				End If
				parent = objFSO.GetParentFolderName(folder)
				If Len(parent) = 0 Or parent = folder Then Exit For
				folder = parent
			Next
		End If
	Next

	FindZaraRoot = ""
End Function

Function GetPythonLauncher(rootFolder)
	Dim pythonw, python
	pythonw = objFSO.BuildPath(rootFolder, ".venv\Scripts\pythonw.exe")
	python = objFSO.BuildPath(rootFolder, ".venv\Scripts\python.exe")

	If objFSO.FileExists(pythonw) Then
		GetPythonLauncher = pythonw
	ElseIf objFSO.FileExists(python) Then
		GetPythonLauncher = python
	Else
		GetPythonLauncher = pythonw
	End If
End Function

Function IsZaraRoot(folder)
	If folder = "" Then
		IsZaraRoot = False
		Exit Function
	End If
	IsZaraRoot = objFSO.FileExists(objFSO.BuildPath(folder, ".venv\Scripts\pythonw.exe")) And _
		objFSO.FileExists(objFSO.BuildPath(folder, "tray.py"))
	If Not IsZaraRoot Then
		IsZaraRoot = objFSO.FileExists(objFSO.BuildPath(folder, ".venv\Scripts\python.exe")) And _
		objFSO.FileExists(objFSO.BuildPath(folder, "tray.py"))
	End If
End Function
