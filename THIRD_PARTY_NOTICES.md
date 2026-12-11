# Third-party notices

iphone-cua is licensed under GPL-3.0-or-later (see `LICENSE`). It builds on:

| Component | Use | License |
|---|---|---|
| [pymobiledevice3](https://github.com/doronz88/pymobiledevice3) 11.70.0 | device tunnel, HID, install, screenshots (imported) | GPL-3.0-or-later |
| [WebDriverAgent](https://github.com/appium/WebDriverAgent) (appium fork, commit `30aac06`) | XCUITest runner, cloned and built locally by `scripts/build-runner`; not vendored | BSD-3-Clause |
| [MCP Python SDK](https://github.com/modelcontextprotocol/python-sdk) 2.3.0 | MCP server | MIT |
| httpx 0.29.0, Starlette 1.10.0, Uvicorn 0.55.0 | HTTP client and daemon server | BSD-3-Clause |
| Pillow 13.0.0 | image handling | MIT-CMU |
| PyJWT 2.15.1 | APNs tokens | MIT |
| pyflakes 4.1.0 | lint (development only) | MIT |

`runner/CUACommands.m` is original code written against WebDriverAgent's headers. `tools/wda_inject.py` copies it into a local WebDriverAgent checkout and turns off one keyboard-preferences call there; the runner you build is WebDriverAgent plus that file, so it carries WebDriverAgent's notice below when you distribute it.

## WebDriverAgent

BSD License

For WebDriverAgent software

Copyright (c) 2015-present, Facebook, Inc. All rights reserved.

Redistribution and use in source and binary forms, with or without modification,
are permitted provided that the following conditions are met:

 * Redistributions of source code must retain the above copyright notice, this
   list of conditions and the following disclaimer.

 * Redistributions in binary form must reproduce the above copyright notice,
   this list of conditions and the following disclaimer in the documentation
   and/or other materials provided with the distribution.

 * Neither the name Facebook nor the names of its contributors may be used to
   endorse or promote products derived from this software without specific
   prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND
ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT HOLDER OR CONTRIBUTORS BE LIABLE FOR
ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES
(INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES;
LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON
ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.
