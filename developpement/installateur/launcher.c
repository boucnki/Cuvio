/* Cuvio.exe : petit lanceur. Démarre runtime\pythonw.exe run_cuvio.py dans le dossier du .exe. */
#include <windows.h>
#include <wchar.h>

int WINAPI wWinMain(HINSTANCE h, HINSTANCE p, PWSTR cmd, int show) {
    wchar_t exe[MAX_PATH * 2], dir[MAX_PATH * 2], py[MAX_PATH * 2], line[MAX_PATH * 6];
    DWORD n = GetModuleFileNameW(NULL, exe, MAX_PATH * 2);
    if (n == 0 || n >= MAX_PATH * 2) return 2;
    wcscpy(dir, exe);
    wchar_t *slash = wcsrchr(dir, L'\\');
    if (!slash) return 2;
    *slash = 0;
    swprintf(py, MAX_PATH * 2, L"%ls\\runtime\\pythonw.exe", dir);
    if (GetFileAttributesW(py) == INVALID_FILE_ATTRIBUTES) {
        MessageBoxW(NULL, L"Le moteur de Cuvio est introuvable. Reinstallez Cuvio.", L"Cuvio", MB_ICONERROR);
        return 3;
    }
    swprintf(line, MAX_PATH * 6, L"\"%ls\" \"%ls\\run_cuvio.py\" %ls", py, dir, cmd ? cmd : L"");
    SetEnvironmentVariableW(L"CUVIO_INSTALLED", L"1");
    STARTUPINFOW si; PROCESS_INFORMATION pi;
    ZeroMemory(&si, sizeof si); si.cb = sizeof si;
    ZeroMemory(&pi, sizeof pi);
    if (!CreateProcessW(NULL, line, NULL, NULL, FALSE, 0, NULL, dir, &si, &pi)) {
        MessageBoxW(NULL, L"Cuvio n'a pas pu demarrer.", L"Cuvio", MB_ICONERROR);
        return 4;
    }
    CloseHandle(pi.hThread); CloseHandle(pi.hProcess);
    return 0;
}
