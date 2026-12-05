# Chunk64

A command-line tool that converts files to Base64 text, splits Base64 into CSV
chunks, and reassembles the original bytes. Use the interactive menu or run a
conversion command directly. It requires Python 3.10+ and uses only the Python
standard library. The installer uses Bash and can run without administrator
access or a network connection.

![Chunk64 running in a terminal with system status and eight conversion options](docs/terminal.png)

## Install once

Clone the repository and run the installer:

```bash
git clone <repository-url> chunk64
cd chunk64
bash install.sh
```

In macOS Terminal or Windows Git Bash, run the installer using its actual path:

```bash
bash "/path/to/chunk64/install.sh"
```

On Windows, a Git Bash path such as `/c/Users/yourname/tools/chunk64/install.sh`
works. Python must already be installed and discoverable as `python3`, `python`,
or `py -3`. The installer checks the version.

Reopen your terminal, then run this from any folder:

```bash
chunk64
```

The installer copies the program to `~/.local/share/chunk64/` and creates
`~/.local/bin/chunk64`. You can move the original download afterward. Re-running
the installer updates the program without duplicating its PATH block. Existing
shell configuration is preserved. The PATH block goes in `.bashrc` and the first
existing Bash login profile (`.bash_profile`, `.bash_login`, `.profile`), or a new
`.bash_profile`. On macOS, `.zshrc` also receives the block.

To update an existing installation, run `bash install.sh` again from the updated
clone. The repository includes `.gitattributes` to preserve LF line endings for
Python and Bash source files on Windows.

## Uninstall

From the repository folder:

```bash
bash uninstall.sh
```

An installed copy remains available after the clone is moved or deleted:

```bash
bash "$HOME/.local/share/chunk64/uninstall.sh"
```

The uninstaller removes the Chunk64 launcher, installed program, its own copy,
the installation record, and marked PATH blocks. It preserves other commands,
shell settings, the clone, and conversion outputs. Empty shell profiles created
by this installer are removed; profiles containing user additions are retained.
Uninstallation is safe to repeat. Reopen the terminal afterward. Python 3.10+
is needed to edit the managed profile blocks.

## Run without installation

To use the tool without installation:

```bash
python3 -I "/path/to/chunk64/chunk64.py"
# Windows also supports: py -3 -I "C:/path/to/chunk64/chunk64.py"
```

`-I` prevents local Python files from shadowing standard-library modules. The
installed launcher always includes it.

## Use the menu

Choose one conversion or a complete workflow:

1. Chunk CSV → Base64 text
2. Base64 text → HTML
3. HTML → Base64 text
4. Base64 text → chunk CSV
5. Chunk CSV → Base64 text → HTML (keeps both outputs)
6. HTML → Base64 text → chunk CSV (keeps both outputs)
7. Any file → Base64 text (including ordinary CSV, JSON, and binary files)
8. Base64 text → any file

**Ordinary CSV versus chunk CSV:** choose option 7 to encode an ordinary table
such as `Name,Amount`, and option 8 to restore its original bytes and columns.
Options 1, 4, 5, and 6 read or produce CSV rows that contain pieces of a Base64
string.

At the input prompt, enter a file, a folder, or `.` for the current folder.
Folders show matching files with numbered indexes. Scanning is nonrecursive;
HTML listings include `.html` and `.htm`, Base64 listings include `.txt` and
`.b64`, and CSV listings include `.csv`. Option 7 lists all file types.
Explicit filenames can have other
extensions; their contents are still checked.

Quoted paths, paths with spaces or Unicode characters, `~`, Windows drive paths,
and Windows Git Bash `/c/...` paths are supported. Shell escape sequences are
not evaluated in prompts: paste the path, with optional surrounding quotes.

Press Enter to accept a suggested output folder, filename, or chunk size.
Outputs default to the directory where you ran the command. Suggested names
are `base64_output_1.txt`, `index_1.html`, and `base64_output_1.csv`; the number
increases when a name is taken. Generic decoded files default to
`file_output_1.bin`; provide the intended name and extension when restoring them.
Base64 text does not contain the original filename or file type.
Menu filenames receive their normal extension
if you omit one. Choose the output folder separately from the filename.

CSV operations offer **Standard** (`ChunkIndex,Base64Chunk`)
or **Custom columns**. On input, custom mode lists the file's headers and asks
for the chunk column and an optional index column. Press Enter at the index
prompt to use file order. On output, choose the chunk column's name and whether
to include a named index column.

CSV rows default to **30,000 Base64 characters**. Any positive row length is
accepted; the last row can be shorter. Enter `b` to return to the menu or `q` to
exit. Ctrl+C cancels the current operation and cleans up its temporary outputs.

The introductory banner, one-line system status, and live byte progress appear
in the interactive menu.
Use `chunk64 --no-color` or set `NO_COLOR` to disable color. Redirected output is
plain text automatically.

## Direct commands

These commands never prompt. Quote shell arguments containing spaces.

```bash
chunk64 csv-to-base64 "chunks.csv" -o "base64.txt"
chunk64 base64-to-html "base64.txt" -o "index.html"
chunk64 html-to-base64 "index.html" -o "encoded.txt"
chunk64 base64-to-csv "encoded.txt" -o "chunks.csv" --chunk-size 30000

chunk64 csv-to-html "chunks.csv" -o "restored.html" --base64-output "joined.txt"
chunk64 html-to-csv "index.html" -o "export.csv" --base64-output "export.txt" --chunk-size 30000

# Preserve an ordinary CSV or any other file byte-for-byte.
chunk64 file-to-base64 "sales.csv" -o "sales.txt"
chunk64 base64-to-file "sales.txt" -o "restored.csv"

# Map custom chunk/index columns; input rows can be out of order.
chunk64 csv-to-base64 "parts.csv" --chunk-column "Payload" --index-column "Sequence" -o "joined.txt"
chunk64 base64-to-csv "joined.txt" --chunk-column "Payload" --index-column "Sequence" -o "parts_out.csv"

# Single-column chunk CSV; read rows in file order.
chunk64 base64-to-csv "joined.txt" --chunk-column "Data" --no-index -o "single.csv"
chunk64 csv-to-base64 "single.csv" --chunk-column "Data" --no-index -o "single_joined.txt"

chunk64 --help
chunk64 html-to-csv --help
chunk64 --version
```

Omit output arguments to use available numbered names in the current directory.
`-o/--output` is the final output; `--base64-output` names the intermediate text
file for either complete workflow. Direct output paths are used exactly as
provided. Their parent folders must already exist. Direct commands accept file
inputs; use the menu for directory scanning.

Existing output files are preserved: select a new filename. Exit codes are `0`
for success, `1` for conversion/I/O errors, `2` for command usage errors, and `130`
for an interrupted direct conversion.

## Embed an HTML page in Power BI

Power BI documents a practical limit of about **32,000 characters per text
value**. A full HTML page can exceed that limit once Base64 expands the size of
the file by roughly one-third. Chunk64 turns the HTML file's bytes into ASCII
text suitable for a data URL, then stores that text across numbered CSV rows.
Each row contains at most **30,000 Base64 characters** by default, leaving room
below the practical limit. Joining those rows in order recovers the original
Base64 string. [Power BI text data types](https://learn.microsoft.com/en-us/power-bi/transform-model/desktop-data-types#text-type)

1. Export a UTF-8 HTML page. Keep the page self-contained where possible, since
   Base64 encodes the file as supplied and leaves external references in place.

   ```bash
   chunk64 html-to-csv page.html -o page-chunks.csv --base64-output page.b64
   ```

2. Import `page-chunks.csv` using **Get data → Text/CSV**. Name the table
   `PageChunks` and set `ChunkIndex` to **Whole number** and `Base64Chunk` to
   **Text**. Load the chunks as separate rows and reassemble them in a measure
   that runs when the visual queries the model.

3. For a visual and environment that allow an iframe with a `data:` URL, use
   this measure. `CONCATENATEX` joins the visible rows by numeric index with no
   separator. Keep one page per table, or filter the rows to one page before
   joining them. [DAX CONCATENATEX](https://learn.microsoft.com/en-us/dax/concatenatex-function-dax) · [Data URL format](https://datatracker.ietf.org/doc/html/rfc2397)

   ```dax
   Embedded Page =
   VAR EncodedPage =
       CONCATENATEX (
           PageChunks,
           PageChunks[Base64Chunk],
           "",
           PageChunks[ChunkIndex], ASC
       )
   RETURN
       IF (
           NOT ISBLANK ( EncodedPage ),
           "<iframe title='Embedded page' style='width:100%;height:450px;border:0' " &
           "src='data:text/html;charset=utf-8;base64," & EncodedPage & "'></iframe>"
       )
   ```

4. Add the measure to **Values** in a compatible HTML custom visual, such as
   the regular edition of **HTML Content**. Test a small, self-contained page
   in both Desktop and the Power BI service. The measure still returns the
   full page, so the visual and host payload limits apply. Power BI Desktop can block
   iframes, and HTML Content Secure (formerly lite) strips them. This example
   has not been tested in Power BI. [HTML Content fields](https://html-content.com/docs/data-roles) · [Visual limitations](https://html-content.com/docs/limitations) · [Edition restrictions](https://html-content.com/enterprise)

To verify the CSV independently, run
`chunk64 csv-to-html page-chunks.csv -o restored.html`. This restores the
original bytes and lets you check the page in a browser before importing it.

## File format and large files

The standard profile uses these headers:

```csv
ChunkIndex,Base64Chunk
1,PGh0bWw+
2,PC9odG1sPg==
```

CSV → Base64 joins these chunks in numeric order. It requires both header names
exactly as shown, and unique, positive indexes starting at 1 with no gaps.
Additional named columns, including `Chunk_Length`, are accepted. With an index,
both default and custom profiles require consecutive unique indexes from 1.
`--no-index` instead joins chunks in their existing file order and streams them
without a temporary database. Header names are case-sensitive. CSV output is
UTF-8 with CRLF record endings and no BOM. The default writes exactly
`ChunkIndex,Base64Chunk`; custom output writes the chosen index/chunk headers or
a single chunk column when using `--no-index`.

Base64 uses the standard alphabet (`+` and `/`) with normal padding. Text input
may have a leading UTF-8 BOM and ASCII spaces, tabs, or line breaks. Output is a
single continuous ASCII string, without a BOM or trailing newline. Invalid
characters, missing/extra padding, and data after padding produce an error.
Supply raw Base64 text without a `data:...;base64,` prefix. HTML and chunk CSV
workflows reject empty inputs. Generic file conversion supports empty files:
an empty file produces empty Base64 text, which decodes back to an empty file.

All file encoding/decoding preserves bytes, including encoding, BOM, and line
endings. Generic conversion retains ordinary CSV columns and rows exactly.
References to external scripts, styles, and images remain references.

The tool reads 64 KiB at a time and carries incomplete Base64 groups across
reads. Splitting a continuous string into CSV rows does not change its encoding.
Unordered CSV chunks use temporary disk-backed SQLite storage with a 2 MiB page
cache. RAM use scales with **one CSV record and the chosen row length**, rather
than the complete file. Very large custom row lengths therefore use more RAM.

Base64 is approximately one-third larger than the original. Allow disk space for
the requested outputs, staged output files, and, when reading CSV, a temporary
database approximately as large as its chunk data. SQLite scratch files use the
system temporary directory; staged outputs use their destination folders.

All outputs are prepared before publication. Normal failures and cancellation
remove temporary files and any outputs created by a failed publication. Two
separate files cannot be published as one filesystem transaction; a power loss
or forced process termination can leave a temporary or partially published job.

## System status and colors

The menu displays a fresh snapshot at startup and whenever the menu returns:

```text
CPU 18%  |  RAM 9.4/16 GiB  |  DISK 120.0 GiB free
```

These are illustrative values; the application reads actual native OS counters.
CPU is sampled over 0.2 seconds, with up to two retries if native counters have
not advanced (at most 0.6 seconds total). RAM shows used/total physical memory; disk shows
free space on the current working directory's volume. No sudo, administrator
access, PowerShell scripts, or additional packages are needed.

Labels are cyan. CPU values are green below 60%, amber from 60% to below 85%,
and red at 85% or above. Disk values are green with at least 15% free, amber
between 5% and 15%, and red below 5%. Unavailable values display grey `N/A`.

On macOS, RAM includes anonymous non-purgeable, wired, and compressed pages,
excluding reclaimable file caches. Its color follows the OS memory pressure
level: normal, warning, or critical; it stays cyan if the pressure reading is
unavailable. On Windows, RAM is total minus available physical memory, colored
green below 70% used, amber below 90%, and red from 90%. Memory accounting can
differ between monitoring tools. CPU/RAM remain `N/A` on other operating systems
or when restricted by local policy; conversions continue to work.

The implementation uses Apple's [Mach statistics definitions](https://github.com/apple-oss-distributions/xnu/blob/main/osfmk/mach/vm_statistics.h)
and Windows [GetSystemTimes](https://learn.microsoft.com/en-us/windows/win32/api/processthreadsapi/nf-processthreadsapi-getsystemtimes)
and [MEMORYSTATUSEX](https://learn.microsoft.com/en-us/windows/win32/api/sysinfoapi/ns-sysinfoapi-memorystatusex).
Windows systems with more than 64 logical CPUs show CPU as `N/A`, since that API
would otherwise report only one processor group.

`--no-color`, `NO_COLOR`, and redirected output suppress ANSI colors. Direct
conversion commands skip the banner and system probes entirely.

## Verify

From the tool/repository root:

```bash
python3 -I tests/test_chunk64.py
python3 -I tests/check_memory.py
bash -n install.sh
bash -n uninstall.sh
```

The memory check creates progressively larger fixtures in a temporary directory,
runs both complete workflows in fresh processes, verifies SHA-256 equality, and
reports Python allocation peaks and process RSS where available. Default fixture
sizes are 8 MiB and 128 MiB; allow roughly 1 GiB of temporary disk space.

Installer tests use the task-specific `CHUNK64_USER_ROOT` variable to isolate
their installation and shell profiles. Your actual home directory is unchanged.
For example, `CHUNK64_USER_ROOT=/tmp/chunk64-demo bash install.sh`
creates an isolated installation there; this override must be an absolute path.
The same variable selects an isolated installation for `uninstall.sh`; an
installed uninstaller also remembers its installation root automatically.

The suite runs with synthetic input in temporary directories. All 41 tests
passed on macOS with Python 3.13 and 3.14. Native Windows Git Bash and the
Python 3.10 runtime still need execution checks.

## License

Chunk64 is released under the [MIT License](LICENSE).
