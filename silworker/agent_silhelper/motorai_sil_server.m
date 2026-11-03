function motorai_sil_server(queueDir)
% MotorAI's own long-running MATLAB for SIL jobs.
% MotorAI starts it once when no shared MATLAB session (matlab.engine.shareEngine) is reachable and sends
% every prepare/run job of every candidate, round and iteration through queueDir, so MATLAB, Simulink and
% the project's Simulink model stay loaded between simulations. MotorAI sends "close" for the model and
% "exit" after the last round. Closing this MATLAB (or Ctrl+C) also ends it; MotorAI starts a new one when
% the next simulation needs it.
queueDir = char(queueDir);
if ~isfolder(queueDir), mkdir(queueDir); end
helperDirectory = fileparts(mfilename('fullpath'));
addpath(helperDirectory);
serverFile = fullfile(queueDir, 'server.json');
info = struct('pid', feature('getpid'), 'release', ['R', version('-release')], ...
    'helper', helperDirectory);
writeJson(serverFile, info);
cleanup = onCleanup(@() deleteIfOwned(serverFile, info.pid)); %#ok<NASGU>
fprintf('[MotorAI] SIL server is running (queue %s).\n', queueDir);
fprintf('[MotorAI] MotorAI closes this MATLAB after the last round; closing it earlier stops running simulations.\n');
suffix = '.request.json';
while true
    entries = dir(fullfile(queueDir, ['*', suffix]));
    if isempty(entries)
        pause(0.2);  % keeps figures and the Simulink editor responsive
        continue;
    end
    names = sort({entries.name});
    requestFile = fullfile(queueDir, names{1});
    claimed = [requestFile(1:end - numel(suffix)), '.running.json'];
    try
        movefile(requestFile, claimed);
    catch
        continue;  % withdrawn by the process that queued it
    end
    stop = false;
    donePath = '';
    try
        entry = jsondecode(fileread(claimed));
        donePath = char(entry.done_path);
        switch char(entry.kind)
            case 'job'
                fprintf('[MotorAI] %s job %s\n', char(datetime('now', 'Format', 'HH:mm:ss')), names{1});
                motorai_sil_job(char(entry.request_file));
                status = 'done';
            case 'close'
                status = motorai_sil_close(char(entry.model_path));
                fprintf('[MotorAI] close %s: %s\n', char(entry.model_path), status);
            case 'exit'
                status = 'exiting';
                stop = true;
            otherwise
                status = 'unknown_request';
        end
    catch failure
        status = ['failed: ', getReport(failure, 'basic', 'hyperlinks', 'off')];
    end
    if ~isempty(donePath)
        try
            writeJson(donePath, struct('status', status));
        catch
        end
    end
    if isfile(claimed), delete(claimed); end
    if stop, break; end
end
end

function writeJson(path, value)
temporary = [path, '.tmp'];
file = fopen(temporary, 'w', 'n', 'UTF-8');
if file < 0
    error('MotorAI:ServerWrite', 'Cannot write %s', path);
end
fprintf(file, '%s', jsonencode(value));
fclose(file);
movefile(temporary, path, 'f');
end

function deleteIfOwned(path, pid)
try
    if isfile(path)
        data = jsondecode(fileread(path));
        if data.pid == pid, delete(path); end
    end
catch
end
end
