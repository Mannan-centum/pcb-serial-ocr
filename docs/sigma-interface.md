# Camera app ↔ SigmaEms interface (v1)

This is the agreement between the two halves of the engraved-number linking station:

- **Camera app** (this repo): reads the number engraved on the PCB and hands it over. Owned by the OCR developer.
- **SigmaEms**: asks for the number, takes the Centum serial from the barcode scanner, links the two and saves them. Owned by the Sigma developer.

Each side may change anything about its own internals. Only what is written here must stay the same. A change to this file needs both owners to agree and raises the version.

`tools/fake_camera_app.py` implements this interface without a camera, so the Sigma side can be built and tested before the real camera app is ready.

---

## 1. Where the camera app listens

- The address is `http://127.0.0.1:<port>`. The app listens on the loopback address only, so nothing on the network can reach it.
- `port = 47100 + <Windows session ID>`

Every signed-in Windows user has a session ID (1, 2, 3 …). Each session runs its own camera app on its own port. Sigma connects to the one in its **own** session, so two people signed in on the same PC (fast user switching) can't clash or reach each other's app. Both sides work out the session ID themselves:

| Side | How |
|---|---|
| Sigma (.NET 4.0) | `Process.GetCurrentProcess().SessionId` |
| Camera app (Python) | `kernel32.ProcessIdToSessionId(GetCurrentProcessId())` |

The base port `47100` is a machine-wide setting on both sides. Change it on both, or on neither.

## 2. Endpoints

All requests and replies are UTF-8 JSON (`Content-Type: application/json`).

Every answer to a valid request uses **HTTP 200**, including failures. The `status` field says what happened. This keeps the Sigma code simple, because .NET's `WebClient` throws on any non-200 reply. HTTP 400 means only "Sigma sent a broken request", which is a bug in Sigma.

### `GET /health`

This lets Sigma check that the camera app is running before it shows the Scan button as available.

```json
{ "ready": true, "version": "1.0", "app": "pcb-serial-ocr", "session_id": 2, "camera": "ok", "message": "" }
```

- `ready`: false while the OCR engine is still loading, which takes about 10 s after the app starts.
- `camera`: `"ok"`, `"not_found"` or `"in_use"` (another program or session has the camera open).

### `POST /scan`

Sigma asks for one engraved number. The camera app opens its camera window on top of Sigma. The operator places the board with the number inside the box, and the app replies after a read, a cancel or a timeout.

Request:

```json
{
  "request_id": "6f1c…",
  "product": "EOS-CTRL-01",
  "format_type": "slots",
  "format": "N5 X3 A1 \"-\" N3-4",
  "timeout_s": 30
}
```

| Field | Required | Meaning |
|---|---|---|
| `request_id` | yes | Any unique text, such as a GUID. It is echoed back so the logs on both sides can be matched. |
| `product` | no | Shown in the camera window so the operator can see which product is expected. |
| `format_type` | yes | `"slots"` or `"sigma"`: the syntax used in `format`. |
| `format` | yes | The engraved-number format for this product, taken from Sigma's product table. See section 4. |
| `timeout_s` | no | The longest time to wait for the operator, 5–120 s. Default is 30. |

Reply:

```json
{
  "request_id": "6f1c…",
  "status": "OK",
  "engraved": "22601276D-902",
  "alternatives": [],
  "score": 0.97,
  "message": ""
}
```

| `status` | Meaning | What Sigma does |
|---|---|---|
| `OK` | Confirmed read. At least 2 reads agreed. | Fill in the engraved-number box. Read method = **OCR**. |
| `CHECK` | A likely read that isn't certain. `alternatives` holds other candidates. | Show `engraved` and `alternatives`, and let the operator pick one or correct it. Read method = **CONFIRMED**. |
| `NOT_FOUND` | No number matching the format was found before the timeout. | Ask the operator to type it in. Read method = **MANUAL**. |
| `CANCELLED` | The operator closed the camera window, or Sigma called `/cancel`. | Nothing. Leave the box as it was. |
| `BUSY` | Another scan is already in progress. | Tell the operator to finish or close the open camera window. |
| `ERROR` | Camera missing or in use, engine failure, or a bad format. `message` says which. | Show `message` and allow manual entry. |

- `engraved` is always **normalised**: upper case, with spaces removed. It is empty unless `status` is `OK` or `CHECK`.
- `alternatives` are normalised the same way, never include `engraved`, and may be empty.
- `score` is 0–1. It is for information only; Sigma must not make decisions from it.

### `POST /cancel`

The body is `{}`. It closes the camera window if one is open, and the pending `/scan` answers `CANCELLED`. Sigma calls it when the linking form is closed during a scan. The reply is `{ "cancelled": true }`, or `false` if no scan was in progress.

## 3. Rules Sigma follows

1. Run the `/scan` call off the UI thread (for example with a `BackgroundWorker`), so the Sigma window doesn't freeze while the operator positions the board.
2. Set the HTTP timeout to `timeout_s + 5` seconds, and set `Proxy = Nothing` so a company proxy setting is never used for `127.0.0.1`.
3. Treat "connection refused", a timeout or broken JSON as `ERROR` with the message *"Camera app not running"*. **Manual entry must always work**, even with no camera app.
4. Before calling `/scan`, call `AllowSetForegroundWindow(ASFW_ANY)` (user32, `ASFW_ANY = -1`). Windows only lets the camera window come to the front if the app in front allows it.
5. Normalise every engraved number before saving or looking it up, whether it was scanned or typed: trim it, convert it to upper case and remove spaces.
6. Keep the base port in Sigma's **application**-scope settings (`App.config`), not user-scope settings, so it is the same for every Windows user.

## 4. Formats

The format comes from Sigma for each product, so the camera app never needs its own product list.

- `"slots"`: `N` = digit, `A` = letter, `X` = letter or digit, `"..."` = literal text. A number after the letter is a fixed length, and `3-4` is a range of lengths.
  Example: `N5 X3 A1 "-" N3-4` matches `22601276D-902`.
- `"sigma"`: the token syntax of `WorkOrder.SerialNoFormat` (`%LIT%`, `$YYWW$`, `!NNNNN!`).

An unknown `format_type`, or a format that can't be parsed, gives `status: "ERROR"` with the reason in `message`.

## 5. Working the same for every Windows user (required for the real camera app)

The camera app must keep working when a different person logs in, when a user's password changes, or when a brand-new user signs in for the first time. These rules make that true:

1. **Machine-wide install.**
   - Program files go in `C:\Program Files\PcbSerialOcr\`, which stays read-only.
   - Everything the app writes goes in `C:\ProgramData\PcbSerialOcr\`: the station config, the serial box (`placement_box.json`) and the logs. The installer gives the `Users` group modify rights on that folder.
2. **OCR models are shared, not per user.** Set `PADDLE_PDX_CACHE_HOME=C:\ProgramData\PcbSerialOcr\models` before PaddleOCR is imported, and install the models with the app. By default PaddleX downloads them into `%USERPROFILE%\.paddlex`, so each new user would get a ~30 s download on the first scan, and it fails behind the office SSL inspection.
3. **Nothing tied to one user:**
   - no `%USERPROFILE%`, `%APPDATA%`, Desktop or OneDrive paths;
   - no `HKEY_CURRENT_USER` settings;
   - no mapped drive letters (use UNC paths if a network path is ever needed);
   - no stored Windows passwords or user names.
4. **Start for every user at sign-in**, from the All Users Startup folder (`C:\ProgramData\Microsoft\Windows\Start Menu\Programs\StartUp`) or `HKLM\Software\Microsoft\Windows\CurrentVersion\Run`.
   - **Not** a scheduled task with a saved password, because it breaks when the password changes.
   - **Not** a Windows service, because services run in session 0 and can't show the camera window on the user's screen.
5. **One instance per session.**
   - Use a named mutex `Local\PcbSerialOcr`. A second copy in the same session exits quietly.
   - Bind the port with exclusive use (`SO_EXCLUSIVEADDRUSE`). Never set `SO_REUSEADDR`, which on Windows lets two programs silently share a port.
6. **Release the camera when idle.** Open it on `/scan` and close it about 60 s after the last scan, so a different session on the same PC can use it.
7. **No admin rights needed at run time.**
   - A raw socket on `127.0.0.1` needs no firewall rule and no `netsh http add urlacl`. Don't switch to `HttpListener` or `http.sys`, which need a URL reservation.
   - The app never connects to the Sigma database and holds no credentials.

Station acceptance test (both sides):

| # | Step | Expected |
|---|---|---|
| 1 | User A signs in and scans a board | OK |
| 2 | Switch user to B while A stays signed in, then scan | OK. B's own camera app on its own port; the camera is released by A's app after idle |
| 3 | Sign out B, sign back in as A, then scan | OK |
| 4 | Change A's password, sign in, then scan | OK |
| 5 | A user who has never signed in on this PC signs in, then scans | OK, with no download or setup prompt |
| 6 | A standard (non-admin) user scans | OK |
| 7 | Close the camera app, then use the Sigma linking form | Sigma says "Camera app not running", and manual entry works |

## 6. Example Sigma client (VB.NET, .NET Framework 4.0)

Add a project reference to `System.Web.Extensions` for `JavaScriptSerializer`.

```vb
Imports System.Net
Imports System.Text
Imports System.Web.Script.Serialization

Public Class EngravedScanResult
    Public Property request_id As String
    Public Property status As String
    Public Property engraved As String
    Public Property alternatives As List(Of String)
    Public Property score As Double
    Public Property message As String
End Class

Public Module CameraAppClient
    ' Same value as the camera app's base port; keep in App.config (application scope).
    Public BasePort As Integer = 47100

    Private Declare Function AllowSetForegroundWindow Lib "user32" (ByVal dwProcessId As Integer) As Boolean
    Private Const ASFW_ANY As Integer = -1

    Public Function CameraAppUrl(ByVal path As String) As String
        Return "http://127.0.0.1:" & (BasePort + Process.GetCurrentProcess().SessionId).ToString() & path
    End Function

    ' Call from a BackgroundWorker, not the UI thread.
    Public Function RequestScan(ByVal product As String, ByVal formatType As String,
                                ByVal format As String, ByVal timeoutS As Integer) As EngravedScanResult
        Dim ser As New JavaScriptSerializer()
        Dim body As String = ser.Serialize(New Dictionary(Of String, Object) From {
            {"request_id", Guid.NewGuid().ToString()},
            {"product", product},
            {"format_type", formatType},
            {"format", format},
            {"timeout_s", timeoutS}})
        Try
            AllowSetForegroundWindow(ASFW_ANY)
            Using wc As New TimeoutWebClient((timeoutS + 5) * 1000)
                wc.Proxy = Nothing
                wc.Encoding = Encoding.UTF8
                wc.Headers(HttpRequestHeader.ContentType) = "application/json"
                Dim reply As String = wc.UploadString(CameraAppUrl("/scan"), "POST", body)
                Dim r As EngravedScanResult = ser.Deserialize(Of EngravedScanResult)(reply)
                If r.alternatives Is Nothing Then r.alternatives = New List(Of String)
                Return r
            End Using
        Catch ex As Exception   ' refused, timed out, bad JSON
            Return New EngravedScanResult With {
                .status = "ERROR", .engraved = "", .alternatives = New List(Of String),
                .message = "Camera app not running (" & ex.Message & ")"}
        End Try
    End Function

    ' Trim, upper-case and remove spaces: use on scanned AND typed numbers.
    Public Function NormaliseEngraved(ByVal s As String) As String
        If s Is Nothing Then Return ""
        Return s.Trim().ToUpperInvariant().Replace(" ", "")
    End Function
End Module

Public Class TimeoutWebClient
    Inherits WebClient
    Private ReadOnly _timeoutMs As Integer
    Public Sub New(ByVal timeoutMs As Integer)
        _timeoutMs = timeoutMs
    End Sub
    Protected Overrides Function GetWebRequest(ByVal address As Uri) As WebRequest
        Dim req As WebRequest = MyBase.GetWebRequest(address)
        req.Timeout = _timeoutMs
        Dim http As HttpWebRequest = TryCast(req, HttpWebRequest)
        If http IsNot Nothing Then http.ReadWriteTimeout = _timeoutMs
        Return req
    End Function
End Class
```

## Changelog

| Version | Change |
|---|---|
| 1.0 | First version. |
