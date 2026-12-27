echo "=== subs (detail) ==="
curl -s -m 5 "localhost:8222/subsz?subs=1" | grep -o 'LEGION[^"]*' | sort | uniq -c | head -12
echo "=== member inbox subs ==="
curl -s -m 5 "localhost:8222/subsz?subs=1" | grep -o '"subject": *"[^"]*"' | sort | uniq -c | head -12
