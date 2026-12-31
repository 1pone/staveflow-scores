# Staveflow 官方曲库

给 [Staveflow](https://github.com/1pone/staveflow) 用的钢琴谱。都是公版作品，数字乐谱本身的许可证也允许再分发。

- `scores/<作曲家>/<作品集>/<曲目>.mxl`：乐谱
- 同名 `.toml`：曲名、难度、来源、许可证、核对情况
- `collections.tsv`：作曲家和作品集的中英文名
- `index.tsv`：Staveflow 读的索引，由 `tools/index.py` 生成，不要手改
- `tools/`：转换和检查用的脚本

收录规则见 [CONTRIBUTING.md](CONTRIBUTING.md)。

## 许可证

每份乐谱各有自己的许可证和署名，写在同名 `.toml` 和 `index.tsv` 里。`tools/` 里的代码是 MIT。
