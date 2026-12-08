Remove-Item (Join-Path ([Environment]::GetFolderPath('Startup')) 'Jarvis.lnk') -ErrorAction SilentlyContinue; "Autostart removed"
