# Scrape JK Revenue CauseList - districts and courts
$ErrorActionPreference = "Stop"
[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12

$baseUrl = "https://rccms.jk.gov.in/rccmsreports/pubcauselist.aspx"
$outputFile = "D:\work\Revenue_CauseList\courts\REJK\Rev_JK_Dist_Court_Mapping.json"

# Create output directory if needed
$outDir = Split-Path $outputFile -Parent
if (-not (Test-Path $outDir)) { New-Item -ItemType Directory -Force -Path $outDir | Out-Null }

# Step 1: GET the initial page
Write-Output "Fetching initial page..."
$session = New-Object Microsoft.PowerShell.Commands.WebRequestSession
$response = Invoke-WebRequest -Uri $baseUrl -WebSession $session -UseBasicParsing
$html = $response.Content

# Parse districts from the initial page - only from DDL_District
$districts = @()
# Use single-line mode (?s) so . matches newlines
if ($html -match '(?s)<select name="ctl00\$ContentPlaceHolder1\$DDL_District".*?</select>') {
    $distBlock = $Matches[0]
    $distRegex = [regex]'<option value="(\d+)">([^<]+)</option>'
    $matches = $distRegex.Matches($distBlock)
    foreach ($m in $matches) {
        $val = $m.Groups[1].Value
        $name = $m.Groups[2].Value
        if ($val -ne "0") {
            $districts += @{ value = $val; name = $name }
        }
    }
}
# Fallback: if no districts found, extract from full HTML
if ($districts.Count -eq 0) {
    Write-Output "WARNING: District block regex failed, trying full HTML extraction..."
    $distRegex = [regex]'<option value="(\d+)">([^<]+)</option>'
    $matches = $distRegex.Matches($html)
    foreach ($m in $matches) {
        $val = $m.Groups[1].Value
        $name = $m.Groups[2].Value
        if ($val -ne "0") {
            $districts += @{ value = $val; name = $name }
        }
    }
}
Write-Output "Found $($districts.Count) districts"

# Helper: extract fields from HTML
function Get-FieldsFromHtml($html) {
    $vs = ""; $vsg = ""; $ev = ""; $h3 = ""
    if ($html -match 'id="__VIEWSTATE" value="([^"]+)"') { $vs = $Matches[1] }
    if ($html -match '__VIEWSTATE\|([^|]+)') { $vs = $Matches[1] }
    if ($html -match 'id="__VIEWSTATEGENERATOR" value="([^"]+)"') { $vsg = $Matches[1] }
    if ($html -match '__VIEWSTATEGENERATOR\|([^|]+)') { $vsg = $Matches[1] }
    if ($html -match 'id="__EVENTVALIDATION" value="([^"]+)"') { $ev = $Matches[1] }
    if ($html -match '__EVENTVALIDATION\|([^|]+)') { $ev = $Matches[1] }
    if ($html -match 'id="ctl00_ContentPlaceHolder1_HiddenField3" value="([^"]+)"') { $h3 = $Matches[1] }
    if ($html -match 'HiddenField3\|([^|]+)') { $h3 = $Matches[1] }
    return @{ viewstate = $vs; vsg = $vsg; eventval = $ev; hidden3 = $h3 }
}

# Extract initial fields
$fields = Get-FieldsFromHtml $html
Write-Output "Initial VIEWSTATE length: $($fields.viewstate.Length)"

# Helper: extract courts from DDL_Court block in response
function Get-CourtsFromResponse($respText) {
    $courts = @()
    # Find the DDL_Court select block
    if ($respText -match '(?s)<select name="ctl00\$ContentPlaceHolder1\$DDL_Court".*?</select>') {
        $courtBlock = $Matches[0]
        $courtRegex = [regex]'<option value="(\d+)">([^<]+)</option>'
        $cm = $courtRegex.Matches($courtBlock)
        foreach ($m in $cm) {
            $cVal = $m.Groups[1].Value
            $cName = $m.Groups[2].Value
            if ($cVal -ne "0") {
                $courts += @{ value = $cVal; name = $cName }
            }
        }
    }
    return $courts
}

# Step 2: For each district, make AJAX postback to get courts
$allResults = @()

foreach ($dist in $districts) {
    $distVal = $dist.value
    $distName = $dist.name
    Write-Output "Fetching courts for $distName ($distVal)..."

    $body = @{
        "ctl00`$ScriptManager1" = "ctl00`$ContentPlaceHolder1`$UpdatePanel1|ctl00`$ContentPlaceHolder1`$DDL_District"
        "__EVENTTARGET" = "ctl00`$ContentPlaceHolder1`$DDL_District"
        "__EVENTARGUMENT" = ""
        "__LASTFOCUS" = ""
        "__VIEWSTATE" = $fields.viewstate
        "__VIEWSTATEGENERATOR" = $fields.vsg
        "__VIEWSTATEENCRYPTED" = ""
        "__EVENTVALIDATION" = $fields.eventval
        "ctl00`$ContentPlaceHolder1`$HiddenField3" = $fields.hidden3
        "ctl00`$ContentPlaceHolder1`$DDL_District" = $distVal
        "ctl00`$ContentPlaceHolder1`$DDL_Court" = "0"
        "__ASYNCPOST" = "true"
    }

    try {
        $resp = Invoke-WebRequest -Uri $baseUrl -WebSession $session -Method POST -Body $body -UseBasicParsing -ContentType "application/x-www-form-urlencoded"
        $respText = $resp.Content

        $courts = Get-CourtsFromResponse $respText

        foreach ($c in $courts) {
            $allResults += @{
                vDistrict = [int64]$distVal
                vCourtName = $c.name
                vDistrictName = $distName
                vCourtCode = [int64]$c.value
            }
        }

        # Update fields for next request from the response
        $newFields = Get-FieldsFromHtml $respText
        if ($newFields.viewstate) { $fields = $newFields }

        Write-Output "  -> Found $($courts.Count) courts"

    } catch {
        Write-Output "  -> ERROR: $_"
    }

    Start-Sleep -Milliseconds 300
}

# Step 3: Write JSON output (matching Rev_HR_Dist_Court_Mapping.json format)
Write-Output ""
Write-Output "Building JSON..."

$jsonArray = "["
$first = $true
foreach ($item in $allResults) {
    if (-not $first) { $jsonArray += "," }
    $jsonArray += "`n  {"
    $jsonArray += "`n    `"vDistrict`": $($item.vDistrict),"
    $jsonArray += "`n    `"vCourtName`": `"$($item.vCourtName -replace '"','\"')`","
    $jsonArray += "`n    `"vDistrictName`": `"$($item.vDistrictName)`","
    $jsonArray += "`n    `"vCourtCode`": $($item.vCourtCode)"
    $jsonArray += "`n  }"
    $first = $false
}
$jsonArray += "`n]"

$utf8NoBom = New-Object System.Text.UTF8Encoding $false
[System.IO.File]::WriteAllText($outputFile, $jsonArray, $utf8NoBom)

Write-Output "Total entries: $($allResults.Count)"
Write-Output "Output written to: $outputFile"

# Also print summary per district
Write-Output ""
Write-Output "=== Summary ==="
$grouped = $allResults | Group-Object vDistrictName
foreach ($g in $grouped) {
    Write-Output "$($g.Name): $($g.Count) courts"
}
