function status = motorai_sil_close(modelFile)
% Close the project-wide model MotorAI kept open in a shared MATLAB session once a competition is
% finished, unless it is simulating, has unsaved edits, or another file with its name is loaded.
modelFile = char(modelFile);
[~, model] = fileparts(modelFile);
status = 'not_loaded';
if ~bdIsLoaded(model), return; end
if ~strcmpi(get_param(model, 'FileName'), modelFile)
    status = 'other_file'; return;
end
if ~strcmp(get_param(model, 'SimulationStatus'), 'stopped')
    status = 'busy'; return;
end
if strcmp(get_param(model, 'Dirty'), 'on')
    status = 'unsaved_changes'; return;
end
close_system(model, 0);
status = 'closed';
end
