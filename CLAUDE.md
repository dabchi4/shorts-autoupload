# youtubeZaliv

Заливка готовых роликов: YouTube через браузер, TikTok через Buffer. Как пользоваться: [docs/GUIDE.md](docs/GUIDE.md).

## Работа с Shorts Studio

Shorts Studio (`C:\!WibeCode\ShortsStudio`) подключена MCP-сервером `shorts-studio` в `.mcp.json`. В ней сценарии автора и правки к видео.

- Сценарий бери оттуда: `list_projects`, затем `get_project`.
- Готовый ролик загружай через `attach_video` и дай автору ссылку на проект.
- Правки забирай через `get_feedback` или `wait_for_feedback`. Исправляй только отмеченное, загружай новую версию и отвечай на каждую правку через `reply_to_note`.
- Сценарий автора без просьбы не меняй.
