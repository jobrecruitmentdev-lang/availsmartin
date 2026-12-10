<?php
/**
 * AvailSmart LiteSpeed-to-Django High Performance Bridge
 */

$sock_path = '/home/u390470426/availsmart/gunicorn.sock';

function send_unavailable_response(string $title, string $heading, string $message, int $retry_seconds = 5): void {
    http_response_code(503);
    header('Retry-After: ' . $retry_seconds);

    $is_ajax = (
        strtolower($_SERVER['HTTP_X_REQUESTED_WITH'] ?? '') === 'xmlhttprequest' ||
        strpos($_SERVER['HTTP_ACCEPT'] ?? '', 'application/json') !== false
    );

    if ($is_ajax) {
        header('Content-Type: application/json; charset=utf-8');
        echo json_encode(['status' => 'unavailable', 'message' => $message]);
        exit;
    }

    header('Content-Type: text/html; charset=utf-8');
    echo '<!DOCTYPE html><html><head><meta http-equiv="refresh" content="' . $retry_seconds . '"><title>' .
        htmlspecialchars($title, ENT_QUOTES, 'UTF-8') .
        '</title></head><body style="font-family:system-ui,-apple-system,sans-serif;text-align:center;padding:60px 20px;background:#0f172a;color:#f8fafc;"><div style="max-width:500px;margin:0 auto;background:#1e293b;padding:40px;border-radius:12px;box-shadow:0 10px 25px rgba(0,0,0,0.3);"><h2 style="margin-top:0;color:#38bdf8;">' .
        htmlspecialchars($heading, ENT_QUOTES, 'UTF-8') .
        '</h2><p style="color:#94a3b8;font-size:15px;line-height:1.6;">' .
        htmlspecialchars($message, ENT_QUOTES, 'UTF-8') .
        '</p></div></body></html>';
    exit;
}

// Wait briefly in case Gunicorn is completing a fast reload before returning 503
if (!file_exists($sock_path)) {
    usleep(300000);
}
if (!file_exists($sock_path)) {
    send_unavailable_response(
        'AvailSmart | Initializing',
        'AvailSmart is warming up...',
        'Our luxury catalog server is initializing. This page will automatically refresh in 5 seconds.',
        5
    );
}

$method = $_SERVER['REQUEST_METHOD'] ?? 'GET';
$uri = $_SERVER['REQUEST_URI'] ?? '/';
$url = "http://localhost" . $uri;

// Resolve request body first so Content-Length and Content-Type match exactly
$body = null;
$override_content_type = null;

if (in_array($method, ['POST', 'PUT', 'PATCH', 'DELETE'], true)) {
    $raw_body = file_get_contents('php://input');
    if (($raw_body === false || $raw_body === '') && !empty($_POST)) {
        // multipart/form-data leaves php://input empty in PHP; serialize $_POST cleanly
        $body = http_build_query($_POST);
        $override_content_type = 'application/x-www-form-urlencoded';
    } else {
        $body = $raw_body ?: '';
    }
}

$headers = [];

foreach ($_SERVER as $key => $value) {
    if (strpos($key, 'HTTP_') === 0) {
        $header_name = str_replace(' ', '-', ucwords(strtolower(str_replace('_', ' ', substr($key, 5)))));
        if (in_array($header_name, ['X-Forwarded-For', 'Cf-Connecting-Ip', 'X-Real-Ip'], true)) {
            continue;
        }
        if ($header_name === 'Host') {
            $headers[] = "Host: " . ($_SERVER['HTTP_HOST'] ?? 'availsmart.in');
        } else {
            $headers[] = "$header_name: $value";
        }
    } elseif ($key === 'CONTENT_TYPE' && !empty($value)) {
        if ($override_content_type) {
            $headers[] = "Content-Type: $override_content_type";
        } else {
            $headers[] = "Content-Type: $value";
        }
    } elseif ($key === 'CONTENT_LENGTH' && !empty($value)) {
        if ($body !== null) {
            $headers[] = "Content-Length: " . strlen($body);
        } else {
            $headers[] = "Content-Length: $value";
        }
    }
}

// Client IP & HTTPS detection (never trust leftmost client-spoofed X-Forwarded-For)
$remote_ip = $_SERVER['REMOTE_ADDR'] ?? '';
if (empty($remote_ip) || $remote_ip === '127.0.0.1' || $remote_ip === '::1') {
    $xff = $_SERVER['HTTP_CF_CONNECTING_IP'] ?? $_SERVER['HTTP_X_FORWARDED_FOR'] ?? '127.0.0.1';
    $xff_parts = array_filter(array_map('trim', explode(',', $xff)));
    $remote_ip = $xff_parts ? end($xff_parts) : '127.0.0.1';
}
$headers[] = "X-Forwarded-For: $remote_ip";
$proto = (!empty($_SERVER['HTTPS']) && $_SERVER['HTTPS'] !== 'off') || ($_SERVER['SERVER_PORT'] ?? 80) == 443 ? 'https' : 'http';
if (isset($_SERVER['HTTP_X_FORWARDED_PROTO'])) {
    $proto = $_SERVER['HTTP_X_FORWARDED_PROTO'];
}
$headers[] = "X-Forwarded-Proto: $proto";

$exec_proxy = function () use ($sock_path, $url, $method, $headers, $body) {
    $ch = curl_init();
    curl_setopt($ch, CURLOPT_UNIX_SOCKET_PATH, $sock_path);
    curl_setopt($ch, CURLOPT_URL, $url);
    if ($method === 'HEAD') {
        curl_setopt($ch, CURLOPT_NOBODY, true);
    } else {
        curl_setopt($ch, CURLOPT_CUSTOMREQUEST, $method);
    }
    curl_setopt($ch, CURLOPT_HTTPHEADER, $headers);
    curl_setopt($ch, CURLOPT_HEADER, true);
    curl_setopt($ch, CURLOPT_RETURNTRANSFER, true);
    curl_setopt($ch, CURLOPT_FOLLOWLOCATION, false);
    curl_setopt($ch, CURLOPT_TIMEOUT, 60);

    if ($body !== null) {
        curl_setopt($ch, CURLOPT_POSTFIELDS, $body);
    }

    $response = curl_exec($ch);
    $errno = curl_errno($ch);
    $header_size = curl_getinfo($ch, CURLINFO_HEADER_SIZE);
    $http_code = curl_getinfo($ch, CURLINFO_HTTP_CODE);
    curl_close($ch);

    return [$response, $errno, $header_size, $http_code];
};

[$response, $curl_err, $header_size, $http_code] = $exec_proxy();

// Single quick retry if socket was mid-swap
if ($curl_err === 7) {
    usleep(300000);
    if (file_exists($sock_path)) {
        [$response, $curl_err, $header_size, $http_code] = $exec_proxy();
    }
}

if ($curl_err !== 0) {
    // Only unlink if connection genuinely failed to connect (dead socket), never on timeout
    if ($curl_err === 7 /* CURLE_COULDNT_CONNECT */) {
        @unlink($sock_path);
    }
    send_unavailable_response(
        'AvailSmart | Reconnecting',
        'Reconnecting to Services...',
        'Re-establishing connection to AvailSmart backend. Auto-refreshing in 5 seconds...',
        5
    );
}

$header_text = substr($response, 0, $header_size);
$resp_body = substr($response, $header_size);

http_response_code($http_code);

$raw_headers = explode("\r\n", $header_text);
foreach ($raw_headers as $h) {
    if (empty($h) || strpos($h, 'HTTP/') === 0) {
        continue;
    }
    if (stripos($h, 'Transfer-Encoding:') === 0) {
        continue;
    }
    header($h, false);
}

if ($method !== 'HEAD') {
    echo $resp_body;
}
