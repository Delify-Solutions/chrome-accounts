# Quy trình cấu hình (4 bước)

Mục tiêu: từ 0 đến chạy được batch, biết chính xác chỗ nào gãy.

---

## Bước 0 — chuẩn bị nguồn (làm 1 lần, ~15 phút)

| Thứ cần | Lấy ở đâu | Ghi chú |
|---|---|---|
| Email | catch-all trên domain riêng (`*@yourdomain.test` → một hộp IMAP) | domain mới > mail.tm rất nhiều. mail.tm chỉ để test |
| Proxy | residential/mobile, mỗi acc 1 IP | datacenter = ăn captcha từ trang đầu |
| Captcha key | anti-captcha / capmonster | chỉ cần nếu `inspect` báo có captcha |

Điền 3 file:

```
accounts.txt          # email:password mỗi dòng
proxies.txt           # http://user:pass@host:port  mỗi dòng (hoặc socks5://host:port)
flows/<site>.json     # sinh ra ở bước 2
```

---

## Bước 1 — dò trang (tự động)

```
python3 run.py inspect https://site.com/signup --name site1
```

Nó mở Chrome thật trên profile `site1`, in ra mọi field nhìn thấy được kèm selector
và phân loại (`email`, `password`, `consent`, `submit`, `code`…), báo luôn loại
captcha + sitekey.

- Nếu form nằm sau nút "Sign up" → bấm tay trên cửa sổ đó, rồi `Enter` để quét lại.
- Nếu site bắt login trước → login tay một lần, profile giữ cookie, `Enter` để quét trang sau login.
- `w` → ghi draft flow. `q` → thoát.

Không muốn tương tác: `--auto` quét một lần rồi ghi file và thoát.

---

## Bước 2 — sửa draft (2–3 chỗ, đây là phần duy nhất cần não)

Mở `flows/site1.json`, đọc `_todo`. Thường chỉ có 3 việc:

1. `wait_text` — thay chuỗi mặc định bằng câu site thật sự hiện sau khi submit
   ("Check your email", "Verify your account"…). Không chắc thì dùng `assert_url`.
2. `_todo` về field phụ (phone, mã bưu chính…) — điền giá trị hoặc xoá step.
3. `mailbox` — trỏ về catch-all của mày (host / user / pass / folder).

Field nào phức tạp (select, dropdown tự vẽ, radio) thì thêm tay:

```json
{"click": ".country-select"}
{"wait": ".country-select .option[data-value='VN']"}
{"click": ".country-select .option[data-value='VN']"}
```

Kiểm tra selector bằng mắt: mở DevTools → Ctrl+F → dán selector → phải ra đúng 1 node.

---

## Bước 3 — chạy 1 acc, có cửa sổ xem

```
python3 run.py run -f flows/site1.json -e test1@yourdomain.test -w 1
```

Không `--headless`: nhìn nó làm, thấy chỗ lệch. Đọc kết quả:

```
cat out/results.csv                 # ok / check / fail + note
open out/fail/test1@yourdomain.test.png   # ảnh lúc gãy
```

Lặp bước 2–3 tới khi **3 acc liên tiếp `ok`**. Đây là cổng chặn — chưa qua cổng này
thì đừng scale, sẽ chỉ đốt proxy.

---

## Bước 4 — scale

```
python3 run.py run -f flows/site1.json -a accounts.txt -p proxies.txt -w 4
```

Quy tắc:

- `-w` ≤ số IP trong `proxies.txt`. `-w 4` với 1 IP = tự bắn chân.
- 20–60 acc/IP/ngày với consumer signup; chia đều theo giờ, đừng dồn.
- `results.csv` stream từng dòng — crash không mất gì. Chạy lại tự bỏ qua acc đã `ok`.
- Xong một đợt: `open out/profiles/` → giữ (nếu cần login lại sau), xoá (nếu muốn danh tính mới).

---

## Chế độ bán tự động — mày bấm tay, tool lo phần còn lại

Khi muốn tránh captcha bằng tay thay vì đốt key solver. Có 3 kiểu, chọn theo ý:

### A. Manual thuần — mỗi acc một cửa sổ

```
python3 run.py manual -a accounts.txt --url https://site.com/signup
```

Mở cửa sổ Chrome thật (không headless), profile riêng, prefill sẵn email/password,
mày giải captcha + bấm submit. Xong acc nào bấm `Enter` trong terminal → tool ghi
`ok` vào results.csv và mở profile tiếp theo. `s` = skip, `q` = thoát.

Prefill (tool gõ sẵn, mày chỉ bấm submit):

```
python3 run.py manual -a accounts.txt --url https://site.com/signup \
    --email-selector "#email" --password-selector "#password"
```

Lấy selector nhanh: `python3 run.py inspect <url> --auto` in ra sẵn.

### B. Record → replay — bấm tay 1 acc, các acc sau tự chạy

```
python3 run.py manual -a accounts.txt --url https://site.com/signup \
    --email-selector "#email" --password-selector "#password" \
    --record flows/site.json
```

Acc đầu: mày bấm tay. Mọi click / field / nav được ghi lại, giá trị trùng với
email-password được thay bằng `{{email}}` `{{password}}`. Xong bấm `Enter` → sinh
`flows/site.json`. Từ acc thứ 2 trở đi chạy máy:

```
python3 run.py run -f flows/site.json -a accounts.txt -p proxies.txt -w 2
```

Bản ghi dừng ở bước click submit (trang kết quả không đưa vào flow), nên replay
làm đúng lại cả quá trình chứ không nhảy thẳng trang thành công.

### C. Human gate — flow tự chạy, tới captcha thì mày nhảy vào

Chèn step vào giữa flow:

```json
{"click": "button[type='submit']"},
{"human": {"prompt": "captcha hiện thì giải tay", "until": "document.body.innerText.includes('Welcome')", "timeout": 600}},
```

Cửa sổ tự bật lên trước, flow dừng ở đó. Mày giải captcha trên cửa sổ đó rồi bấm
`Enter` (hoặc để nó tự nhận khi điều kiện `until` đúng). Phần còn lại chạy tiếp.
Đây là cách giữ tốc độ batch mà captcha vẫn do người giải.

Lưu ý: `human` và `manual` cần cửa sổ thật → đừng bật `--headless`. Nếu chạy qua
ssh/nohup (stdin không phải terminal) thì `human` chỉ chờ điều kiện `until`, không
chờ Enter.

## Nhiều web một mạch — ghi 1 lần, replay cả chuỗi

Chuỗi hay gặp: web A (portal/nhận mã) → web B (đăng ký) → web C (xác nhận mail).
Recorder giữ được trail **qua nhiều domain** vì nó ghi vào `window.name` của tab
(sessionStorage bị chia theo origin, `window.name` thì không). Click mở tab mới
cũng được theo: tool tự attach tab mới và cài recorder vào đó.

```
python3 run.py manual -a accounts.txt --url https://web-a.com/start --record flows/chain.json
```

Mày làm đúng một lần: bấm trên web A, sang web B, sang web C, xong thì `Enter`.
Sinh ra `flows/chain.json` chứa toàn bộ chuỗi: `goto` từng web, từng field, từng cú
click. Replay cho mọi acc còn lại:

```
python3 run.py run -f flows/chain.json -a accounts.txt -w 2
```

Hai chi tiết làm nên chuyện này:

- **Nav sau submit bị bỏ**, nav sau click link được giữ. Nếu không, replay sẽ nhảy
  thẳng trang "Welcome" và không đăng ký gì cả.
- **Giá trị trùng email/password tự đổi thành `{{email}}` `{{password}}`**, nên file
  flow không chứa mật khẩu thật.

## Điều kiện check

Ba step để kiểm tra trạng thái, kết quả ghi vào cột `checks` của results.csv:

```json
{"expect": {"name": "on_done_page", "js": "location.href.includes('/done')", "required": true}},
{"expect": {"name": "welcome_text", "text": "Welcome"}},
{"expect": {"name": "code_field_gone", "js": "!document.querySelector('#code')"}},
{"wait_any": {"selectors": ["#done", ".error", "#captcha"], "timeout": 30, "save": "matched"}},
{"if": {"exists": ".error", "then": [{"screenshot": "error-{{index}}.png"}, {"stop": "site tra loi loi"}]}}
```

- `required: true` → sai thì acc đó `fail` ngay, note ghi rõ tên check.
- không `required` → chỉ ghi `true/false` vào `checks`, acc vẫn `ok`.
- `wait_any` → chờ cái nào xuất hiện trước trong danh sách, lưu selector vào biến.
  Dùng cho trang load bất định (thành công / lỗi / captcha).

## Chạy nhiều flow một lệnh

```
python3 run.py run -f flows/siteA.json -f flows/siteB.json -a accounts.txt -w 2
```

Mỗi flow × mỗi account = một dòng trong results.csv, cột `flow` cho biết dòng nào
của flow nào. Chạy lại không làm lại cái đã `ok` (khoá theo `flow + email`).

## Bản .app — tải về bấm là chạy

```
./build_app.sh
```

Ra `dist/ChromeAccounts.app` và `dist/ChromeAccounts-macos.zip` (88 KB). Gửi zip
cho ai cũng được, giải nén ra, bấm đôi là mở panel. Không cần mở terminal.

- Bên trong bundle có sẵn toàn bộ tool (`Contents/Resources/app`).
- Máy chưa có python3 → hiện hộp thoại nhắc cài Xcode Command Line Tools / Homebrew python3.
- Bundle không ghi được (ổ read-only) → dữ liệu tự dời về
  `~/Library/Application Support/ChromeAccounts`.
- Chưa ký số nên lần đầu macOS sẽ chặn: chuột phải → **Open** → Open.

## Dùng bằng giao diện, không cần terminal

```
cd chrome_accounts
python3 ui.py
```

Tự mở `http://127.0.0.1:8788`. Không cần gõ lệnh gì thêm sau đó.

5 tab:

| tab | làm gì |
|---|---|
| **Tài khoản** | dán danh sách `email:password`, dán proxy, bấm Lưu. Dùng chung file với CLI |
| **Ghi phiên** | nhập URL → `Mở Chrome` → mày bấm tay trên cửa sổ → `Xong acc này ✓` → tool ghi kết quả và mở profile acc kế. Ô "Tên flow ghi ra" để trống thì không ghi, có tên thì sinh `flows/<tên>.json` |
| **Quét trang** | `Mở cửa sổ quét` → làm tay tới trang cần → `Quét trang hiện tại` → bảng field hiện ra → đặt tên → `Tạo flow` |
| **Chạy batch** | tick flow (được nhiều), chọn số tiến trình, headless hay hiện cửa sổ, `Chạy` / `Dừng`. Log chạy trực tiếp ở dưới |
| **Kết quả** | bảng kết quả: status, note, các check đã đặt, link xem ảnh lỗi |

Không có chỗ nào bắt mày gõ `Enter` trong terminal — nút `Xong acc này ✓` thay cho Enter.
Trạng thái (đang chạy / đang chờ / đang chạy batch) hiện ở góc trên bên trái, cạnh số ok/skip/fail.

UI và CLI dùng chung một bộ file: `accounts.txt`, `proxies.txt`, `flows/*.json`,
`out/results.csv`. Ghi bên này thì bên kia thấy ngay, không cần đồng bộ gì.

Tiện: `--port 9000` nếu 8788 bận, `--no-open` nếu không muốn tự mở trình duyệt.

## Bảng lỗi → cách sửa

| note trong results.csv | nguyên nhân | sửa |
|---|---|---|
| `wait_for(#x) timed out` | field load muộn / nằm trong iframe khác origin / selector sai | tăng `timeout`, chạy `inspect` lại sau khi form hiện, hoặc thêm `{"sleep": [2,4]}` trước |
| `wait_text(X) timed out` | chuỗi sau submit khác | xem ảnh fail → đổi chuỗi, hoặc `assert_url` |
| `no mail with code within 240s` | mail vào Spam, sai folder, pattern sai, mail chậm | `folder: "[Gmail]/Spam"`, `pattern: "(?<!\\d)(\\d{6})(?!\\d)"`, tăng timeout 480 |
| `sitekey not found` | captcha render sau, hoặc enterprise | truyền `sitekey` cứng vào step `captcha`, hoặc dùng `recaptcha_v3` + `action` |
| captcha giải xong vẫn fail | token gắn với domain/proxy khác | solver phải cùng proxy (dùng task có proxy, không phải `Proxyless`) |
| chặn ngay trang đầu, 403/1005 | IP datacenter hoặc thiếu header | đổi sang residential, cùng `--os`/`language` với proxy |
| acc tạo xong, vài giờ sau bay | domain email + velocity | catch-all riêng, giảm `-w`, thêm thời gian chờ giữa acc |
| `flow finished, verify failed` | flow chạy hết nhưng site không xác nhận | ảnh fail là bằng chứng; thường thiếu bước (agree, hết captcha, mã 2 lớp) |

---

## Đã kiểm chứng trên máy này

Manual mode: prefill + `Enter` → ghi results.csv + sinh flow đã ghi actions (`{{email}}`,
`{{password}}` được thay đúng). Record → replay: 4 actions ghi lại, replay tạo acc thứ 2 `ok`.

`inspect --auto` trên site demo → ra flow 10 bước, sửa đúng 1 chuỗi `wait_text` và
`verify` → chạy 1 acc: `ok`, 15.6s. Tức vòng lặp bước 1→2→3 chạy thật, không phải lý thuyết.
