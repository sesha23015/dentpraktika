<?php
declare(strict_types=1);

const API_ORIGIN = 'https://136-234-151-186.sslip.io';
const MAX_BODY_BYTES = 65536;

function fail(int $status): never
{
    http_response_code($status);
    header('Content-Type: application/json; charset=utf-8');
    header('Cache-Control: no-store');
    echo '{"error":{"message":"Сервис временно недоступен. Повторите попытку."}}';
    exit;
}

$uri = $_SERVER['REQUEST_URI'] ?? '';
$path = parse_url($uri, PHP_URL_PATH);
$method = $_SERVER['REQUEST_METHOD'] ?? '';
if (!is_string($path) || !preg_match('~^/api/v1/[a-z0-9]+(?:[/-][a-z0-9]+)*$~D', $path)) {
    fail(404);
}
if (!in_array($method, ['GET', 'POST', 'PATCH'], true)) {
    fail(405);
}

$headers = ['Accept: application/json'];
foreach ([
    'CONTENT_TYPE' => 'Content-Type',
    'HTTP_COOKIE' => 'Cookie',
    'HTTP_ORIGIN' => 'Origin',
    'HTTP_X_CSRF_TOKEN' => 'X-CSRF-Token',
] as $key => $name) {
    $value = $_SERVER[$key] ?? '';
    if ($value !== '' && !preg_match('/[\r\n]/', $value)) {
        $headers[] = "$name: $value";
    }
}

$upstream = curl_init(API_ORIGIN . $uri);
$responseHeaders = [];
curl_setopt_array($upstream, [
    CURLOPT_CUSTOMREQUEST => $method,
    CURLOPT_HTTPHEADER => $headers,
    CURLOPT_RETURNTRANSFER => true,
    CURLOPT_FOLLOWLOCATION => false,
    CURLOPT_CONNECTTIMEOUT => 10,
    CURLOPT_TIMEOUT => 85,
    CURLOPT_HEADERFUNCTION => static function ($handle, string $line) use (&$responseHeaders): int {
        if (preg_match('~^HTTP/~i', $line)) {
            $responseHeaders = [];
        } elseif (preg_match('/^(Content-Type|Set-Cookie|Retry-After):/i', $line)) {
            $responseHeaders[] = trim($line);
        }
        return strlen($line);
    },
]);

if ($method !== 'GET') {
    $body = file_get_contents('php://input', false, null, 0, MAX_BODY_BYTES + 1);
    if ($body === false) {
        fail(400);
    }
    if (strlen($body) > MAX_BODY_BYTES) {
        fail(413);
    }
    curl_setopt($upstream, CURLOPT_POSTFIELDS, $body);
}

$result = curl_exec($upstream);
$status = (int) curl_getinfo($upstream, CURLINFO_RESPONSE_CODE);
if ($result === false || $status < 200 || ($status >= 300 && $status < 400)) {
    fail(502);
}

http_response_code($status);
header('Cache-Control: no-store');
header('X-Dentcourse-Region: NSK-1');
foreach ($responseHeaders as $header) {
    header($header, false);
}
if ($status !== 204) {
    echo $result;
}
