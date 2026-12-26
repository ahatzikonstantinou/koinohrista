#Powershell command to create the .vsix file that will be installed as extension in vs code without the need of npx
$pkg = Get-Content .\package.json -Raw | ConvertFrom-Json
$name = $pkg.name
$ver  = $pkg.version
$pub  = $pkg.publisher
$disp = $pkg.displayName
$desc = $pkg.description
$vsix = ".\$name-$ver.vsix"

$tmp = Join-Path $env:TEMP "vsix_build_$name"
if (Test-Path $tmp) { Remove-Item $tmp -Recurse -Force }
New-Item -ItemType Directory -Path "$tmp\extension" | Out-Null

# Αντιγραφή όλων των αρχείων (μαζί με το README.md)
Copy-Item .\package.json, .\extension.js, .\auto_step.ahk, .\README.md -Destination "$tmp\extension\" -Force

# 1. Δημιουργία [Content_Types].xml (με υποστήριξη .md)
@"
<?xml version="1.0" encoding="utf-8"?>
<Types xmlns="http://openxmlformats.org">
  <Default Extension=".json" ContentType="application/json"/>
  <Default Extension=".js" ContentType="application/javascript"/>
  <Default Extension=".ahk" ContentType="text/plain"/>
  <Default Extension=".md" ContentType="text/markdown"/>
  <Default Extension=".vsixmanifest" ContentType="text/xml"/>
</Types>
"@ | Set-Content -Path "$tmp\[Content_Types].xml" -Encoding UTF8

# 2. Δημιουργία extension.vsixmanifest (με δήλωση του README.md)
@"
<?xml version="1.0" encoding="utf-8"?>
<PackageManifest Version="2.0.0" xmlns="http://microsoft.com">
  <Metadata>
    
    <DisplayName>$disp</DisplayName>
    <Description xml:space="preserve">$desc</Description>
  </Metadata>
  <Installation>
    <InstallationTarget Id="Microsoft.VisualStudio.Code"/>
  </Installation>
  <Dependencies/>
  <Assets>
    <Asset Type="Microsoft.VisualStudio.Code.Manifest" Path="extension/package.json" Addressable="true"/>
    <Asset Type="Microsoft.VisualStudio.Services.Content.Details" Path="extension/README.md" Addressable="true"/>
  </Assets>
</PackageManifest>
"@ | Set-Content -Path "$tmp\extension.vsixmanifest" -Encoding UTF8

# 3. Πακετάρισμα σε .vsix και καθαρισμός temp
if (Test-Path $vsix) { Remove-Item $vsix -Force }
$zipTmp = "$tmp\$name-$ver.zip"
Compress-Archive -Path "$tmp\*" -DestinationPath $zipTmp -Force
Move-Item $zipTmp $vsix -Force
Remove-Item $tmp -Recurse -Force

Write-Host "Created with README.md: $vsix" -ForegroundColor Green

# 4. Εγκατάσταση στο VS Code
#code --install-extension $vsix --force
