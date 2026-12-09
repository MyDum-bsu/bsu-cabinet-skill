
$(function () {
    $('.left-tabs').TabsList(function (vl, obj) {
        $('.table-list>div').hide();
        $('.table-list>div[vl="' + vl + '"]').show();
    });
 
    Edit_Init('RatingPTS/DataInputSave', function (res) { ReCount(res); })
    Event_Init('RatingPTS/DataInputStatus')
    Edit_Activate();

    $('.toolbar-menu-main').ToolBarMdi([{
        title: 'Загрузить', cl: 'file-excel', func: function () {
            Send('RatingPTS/DataInputExcel', 0, function (res) { });
        }
    }]);

    ReCount(null);

    if ($('#RateUchYear').attr('status') == '0') {
        $('#RateUchYear').click(function () {
            $('.rate-list').RadioList('set', $('#RateUchYear').text());
            DOpen('.RateUchYear-dialog');
        }).css('border', '2px solid black')
    }


    $('.RateUchYear-dialog').dialog({
        title: 'Доля ставки', width: 400, dialogClass: 'dialog-work', autoOpen: false, modal: true, buttons: [
            {
                text: 'Применить', click: function () {
                    $(this).dialog('close');
                    var vl = { Key: $('.rate-list').RadioList('val') };
                    SendModel('RatingPTS/DataInputSaveRate', vl, function (res) {
                        window.location.reload();
                    });
                }
            }, DClose()
            ]
    });

    $('.rate-list').RadioList();


});

function ReCount(res) {
    if (res != null) {
        $('.for-sum-' + res.table).text(res.table_value);
    }
    var sum = 0;
    $('.for-sum').each(function(){ sum+=parseInt($(this).text());});
    $('.for-sum-all').text(sum);
}

