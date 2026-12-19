# Generate credentials for an isolated localhost HTTPS endpoint.
param([string]$Directory = (Join-Path $PSScriptRoot '../nginx/tls'))
$ErrorActionPreference = 'Stop'
$absolute = [IO.Path]::GetFullPath($Directory)
[IO.Directory]::CreateDirectory($absolute) | Out-Null
$certPath = Join-Path $absolute 'cert.pem'
$keyPath = Join-Path $absolute 'key.pem'
if ((Test-Path -LiteralPath $certPath) -or (Test-Path -LiteralPath $keyPath)) {
    throw 'TLS files already exist. Use the existing pair or choose another directory.'
}
$key = [Security.Cryptography.RSA]::Create(2048)
try {
    $request = [Security.Cryptography.X509Certificates.CertificateRequest]::new(
        'CN=localhost', $key, [Security.Cryptography.HashAlgorithmName]::SHA256,
        [Security.Cryptography.RSASignaturePadding]::Pkcs1)
    $names = [Security.Cryptography.X509Certificates.SubjectAlternativeNameBuilder]::new()
    $names.AddDnsName('localhost')
    $names.AddIpAddress([Net.IPAddress]::Loopback)
    $request.CertificateExtensions.Add($names.Build())
    $cert = $request.CreateSelfSigned([DateTimeOffset]::UtcNow.AddMinutes(-5), [DateTimeOffset]::UtcNow.AddDays(30))
    try {
        [IO.File]::WriteAllText($certPath, $cert.ExportCertificatePem())
        [IO.File]::WriteAllText($keyPath, $key.ExportPkcs8PrivateKeyPem())
    } finally { $cert.Dispose() }
} finally { $key.Dispose() }
