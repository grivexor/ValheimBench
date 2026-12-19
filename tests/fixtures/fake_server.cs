using System;
using System.IO;
using System.Threading;

class FakeServer
{
    static void Main(string[] args)
    {
        string logPath = null, world = "Dedicated", port = "2456", name = "server", savedir = "";
        bool crash = false;
        for (int i = 0; i < args.Length; i++)
        {
            if (args[i] == "-logFile" && i + 1 < args.Length) logPath = args[i + 1];
            else if (args[i] == "-world" && i + 1 < args.Length) world = args[i + 1];
            else if (args[i] == "-port" && i + 1 < args.Length) port = args[i + 1];
            else if (args[i] == "-name" && i + 1 < args.Length) name = args[i + 1];
            else if (args[i] == "-savedir" && i + 1 < args.Length) savedir = args[i + 1];
            else if (args[i] == "-crash") crash = true;
        }
        Action<string> log = s =>
        {
            if (logPath != null) File.AppendAllText(logPath, s + "\r\n");
            Console.WriteLine(s);
        };
        log("ARGS: " + string.Join("|", args));
        log("Valheim fake server starting: " + name + " world " + world + " port " + port);
        log("Valheim fake server stdout marker");
        if (crash)
        {
            log("Simulated crash");
            Environment.Exit(3);
        }
        log("Server started");
        string line;
        while ((line = Console.ReadLine()) != null)
        {
            line = line.Trim();
            log("Console command: " + line);
            if (line == "save")
            {
                log("World saved");
                if (savedir.Length > 0)
                {
                    string w = Path.Combine(savedir, "worlds_local");
                    Directory.CreateDirectory(w);
                    File.WriteAllText(Path.Combine(w, world + ".db"), "fake-world");
                    File.WriteAllText(Path.Combine(savedir, "adminlist.txt"), "admin");
                }
            }
            if (line == "exit")
            {
                log("Shutting down");
                Thread.Sleep(200);
                return;
            }
        }
        Thread.Sleep(60000);
    }
}
